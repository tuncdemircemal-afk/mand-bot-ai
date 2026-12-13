import hashlib
import io
import os
import uuid
from datetime import datetime

import groq
import streamlit as st
from audio_recorder_streamlit import audio_recorder
from groq import Groq
from gtts import gTTS

st.set_page_config(page_title="AIVA | AI Mentor", page_icon="🌐", layout="wide")

# llama-3.3-70b-versatile 16 Ağustos 2026'da ücretsiz/developer planlarında kapatıldı
MODEL_NAME = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
STT_MODEL_NAME = os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")


# ====================== GROQ CLIENT + KEY ROTATION ======================
# Bu hatalarda sıradaki anahtara geçilir
ROTATABLE_ERRORS = (
    groq.RateLimitError,          # 429
    groq.AuthenticationError,     # 401
    groq.PermissionDeniedError,   # 403
    groq.APIConnectionError,      # bağlantı hatası ve zaman aşımı
    groq.InternalServerError,     # 5xx
)


class AllKeysFailedError(Exception):
    def __init__(self, reasons):
        super().__init__("Tüm Groq anahtarları başarısız oldu.")
        self.reasons = reasons


def get_api_keys():
    # Önce st.secrets, bulunamazsa ortam değişkeni
    try:
        raw = st.secrets["GROQ_API_KEYS"]
    except (KeyError, FileNotFoundError):
        raw = os.getenv("GROQ_API_KEYS", "")

    # Hem "k1,k2,k3" metnini hem de TOML listesini destekler
    items = raw.split(",") if isinstance(raw, str) else raw
    keys = [str(k).strip() for k in items if str(k).strip()]
    return list(dict.fromkeys(keys))  # tekrar edenleri sırayı bozmadan at


def describe_failure(e):
    if isinstance(e, groq.RateLimitError):
        return "kota / istek limiti doldu (429)"
    if isinstance(e, groq.AuthenticationError):
        return "anahtar geçersiz (401)"
    if isinstance(e, groq.PermissionDeniedError):
        return "erişim reddedildi (403)"
    if isinstance(e, groq.APIConnectionError):
        return "bağlantı hatası veya zaman aşımı"
    return f"Groq sunucu hatası ({e.status_code})"


def call_with_rotation(request):
    """request(client) çağrısını, başarılı olana kadar sıradaki anahtarlarla dener."""
    keys = get_api_keys()
    if not keys:
        st.error(
            "GROQ_API_KEYS bulunamadı. `.streamlit/secrets.toml` dosyasına "
            "veya Streamlit Cloud'daki Secrets bölümüne ekle."
        )
        st.stop()

    start = st.session_state.key_index % len(keys)
    reasons = []

    for offset in range(len(keys)):
        index = (start + offset) % len(keys)
        # max_retries=0: aynı anahtarda beklemek yerine hemen diğerine geç
        client = Groq(api_key=keys[index], timeout=30.0, max_retries=0)
        try:
            result = request(client)
        except ROTATABLE_ERRORS as e:
            reasons.append(f"Anahtar {index + 1}: {describe_failure(e)}")
            continue
        st.session_state.key_index = index  # çalışan anahtarı hatırla
        return result

    raise AllKeysFailedError(reasons)


def explain_error(e):
    # Ham API mesajları bilerek gösterilmiyor: hiçbir anahtar ekrana sızmasın
    if isinstance(e, AllKeysFailedError):
        details = "\n".join(f"- {r}" for r in e.reasons)
        return f"Tüm API anahtarları denendi, istek tamamlanamadı. Biraz sonra tekrar dene.\n\n{details}"
    if isinstance(e, groq.NotFoundError):
        return f"Model bulunamadı veya kapatılmış: {MODEL_NAME} / {STT_MODEL_NAME}"
    if isinstance(e, groq.APIStatusError):
        return f"Groq isteği reddetti (HTTP {e.status_code})."
    if isinstance(e, ValueError):
        return f"Hata: {e}"
    return f"Beklenmeyen bir hata oluştu ({type(e).__name__})."


def transcribe(audio_bytes):
    result = call_with_rotation(
        lambda client: client.audio.transcriptions.create(
            file=("audio.wav", audio_bytes),
            model=STT_MODEL_NAME,
            language="en",
            temperature=0.0,
            response_format="verbose_json",
        )
    )
    # Whisper sessizlikte metin uydurabilir; "konuşma yok" görünen parçaları at
    segments = getattr(result, "segments", None)
    if segments:
        return "".join(
            s["text"]
            for s in segments
            if not (s.get("no_speech_prob", 0) > 0.6 and s.get("avg_logprob", 0) < -1.0)
        ).strip()
    return (result.text or "").strip()


def chat_completion(messages):
    options = {}
    if MODEL_NAME.startswith("openai/gpt-oss"):
        # Kısa sohbet için az düşünsün, düşünme metni yanıta karışmasın
        options = {"reasoning_effort": "low", "include_reasoning": False}

    res = call_with_rotation(
        lambda client: client.chat.completions.create(
            model=MODEL_NAME,
            messages=messages,
            **options,
        )
    )
    return res.choices[0].message.content or ""


# ====================== SESSION STATE ======================
def init_session_state():
    defaults = {
        "chats": {},
        "current_chat_id": None,
        "audio_queue": None,
        "last_audio_hash": None,
        "pending_tts": None,
        "level": "B1",
        "key_index": 0,
    }
    for name, value in defaults.items():
        if name not in st.session_state:
            st.session_state[name] = value

def reset_audio_state():
    # last_audio_hash bilerek korunuyor: yoksa eski ses kaydı tekrar gönderilir
    st.session_state.audio_queue = None
    st.session_state.pending_tts = None


def create_new_chat():
    chat_id = str(uuid.uuid4())[:8]
    st.session_state.chats[chat_id] = {
        "title": "New Chat",
        "messages": [],
        "stats": {"total_words": 0, "mistakes": 0},
        "created": datetime.now().strftime("%d.%m %H:%M"),
    }
    st.session_state.current_chat_id = chat_id
    reset_audio_state()
    return chat_id


init_session_state()

if st.session_state.current_chat_id not in st.session_state.chats:
    create_new_chat()

current = st.session_state.chats[st.session_state.current_chat_id]

# ====================== UI ======================
st.markdown("""
    <style>
    .stApp { background-color: #0b0f19; color: #e2e8f0; }
    .stSidebar { background-color: #111827 !important; border-right: 1px solid #1f2937; }

    .metric-card {
        background: linear-gradient(135deg, #1e293b 0%, #0f172a 100%);
        padding: 14px 16px; border-radius: 12px;
        border: 1px solid #3b82f6; margin-bottom: 12px;
        font-size: 14px;
    }

    .aiva-avatar {
        width: 58px; height: 58px;
        background: radial-gradient(circle, #3b82f6 0%, #1d4ed8 100%);
        border-radius: 50%; margin: 0 auto 8px;
        display: flex; align-items: center; justify-content: center;
        box-shadow: 0 0 18px rgba(59, 130, 246, 0.45);
        font-size: 28px;
    }

    section[data-testid="stSidebar"] button {
        border-radius: 10px !important;
        font-size: 13.5px !important;
        padding: 0.45rem 0.75rem !important;
    }

    button[kind="secondary"] {
        background-color: transparent !important;
        border: 1px solid #374151 !important;
        color: #9ca3af !important;
    }
    button[kind="secondary"]:hover {
        background-color: #1f2937 !important;
        border-color: #ef4444 !important;
        color: #f87171 !important;
    }

    button[kind="primary"] {
        background: linear-gradient(135deg, #1e40af 0%, #1d4ed8 100%) !important;
        border: 1px solid #3b82f6 !important;
    }
    </style>
""", unsafe_allow_html=True)

# ====================== SIDEBAR ======================
with st.sidebar:
    st.markdown("<div class='aiva-avatar'>🌐</div>", unsafe_allow_html=True)
    st.markdown("<h3 style='text-align: center; margin-bottom: 4px;'>AIVA CORE</h3>", unsafe_allow_html=True)
    st.markdown("<p style='text-align: center; color: #64748b; font-size: 12px; margin-top: 0;'>English Mentor • Groq</p>", unsafe_allow_html=True)

    if st.button("＋  New Chat", use_container_width=True, type="primary"):
        create_new_chat()
        st.rerun()

    st.markdown("")

    st.session_state.level = st.select_slider(
        "Target Level",
        options=["A1", "A2", "B1", "B2", "C1"],
        value=st.session_state.level,
    )

    st.divider()

    st.markdown(f"""
    <div class="metric-card">
        📝 Words: {current['stats']['total_words']}<br>
        ⚠️ Mistakes: {current['stats']['mistakes']}
    </div>
    """, unsafe_allow_html=True)

    if st.button("↺  Reset This Chat", use_container_width=True):
        current["messages"] = []
        current["stats"] = {"total_words": 0, "mistakes": 0}
        current["title"] = "New Chat"
        reset_audio_state()
        st.rerun()

    st.divider()
    st.markdown("##### Recent Chats")

    sorted_chats = sorted(
        st.session_state.chats.items(),
        key=lambda x: x[1]["created"],
        reverse=True,
    )

    for chat_id, chat in sorted_chats:
        is_active = chat_id == st.session_state.current_chat_id
        cols = st.columns([0.82, 0.18])

        with cols[0]:
            title = chat["title"]
            if len(title) > 26:
                title = title[:24] + "…"

            if st.button(
                title,
                key=f"select_{chat_id}",
                use_container_width=True,
                type="primary" if is_active else "secondary",
                help=f"Created: {chat['created']}",
            ):
                st.session_state.current_chat_id = chat_id
                reset_audio_state()
                st.rerun()

        with cols[1]:
            if st.button("✕", key=f"del_{chat_id}", help="Delete", use_container_width=True):
                del st.session_state.chats[chat_id]
                if st.session_state.current_chat_id == chat_id:
                    if st.session_state.chats:
                        newest = max(st.session_state.chats.items(), key=lambda x: x[1]["created"])
                        st.session_state.current_chat_id = newest[0]
                    else:
                        create_new_chat()
                st.rerun()

# ====================== MAIN ======================
st.title("AIVA Intelligence")
st.caption(f"**{current['title']}**  ·  {current['created']}  ·  Powered by Groq")

for m in current["messages"]:
    with st.chat_message(m["role"]):
        st.markdown(m["content"])

if st.session_state.audio_queue is not None:
    st.audio(st.session_state.audio_queue, format="audio/mp3", autoplay=True)
    st.session_state.audio_queue = None

st.divider()
st.caption("🎤 Sesle konuşmak için mikrofonu kullan veya aşağıdan yaz:")

audio_bytes = audio_recorder(
    text="",
    icon_size="2x",
    pause_threshold=2.5,
    key="audio_recorder",
)

user_query = st.chat_input("Message AIVA...")

final_text = None

# ---------- SES → METİN (STT) ----------
if audio_bytes is not None:
    audio_hash = hashlib.md5(audio_bytes).hexdigest()

    if audio_hash != st.session_state.last_audio_hash:
        st.session_state.last_audio_hash = audio_hash

        try:
            with st.spinner("Sesini dinliyorum..."):
                transcribed = transcribe(audio_bytes)

            if transcribed:
                final_text = transcribed
                st.toast(f"🎤 Duyduğum: {transcribed[:60]}{'...' if len(transcribed) > 60 else ''}", icon="🗣️")
            else:
                st.warning("Ses algılanamadı veya çok kısa.")
        except Exception as e:
            st.error(explain_error(e))

# ---------- YAZILI MESAJ ----------
if user_query and user_query.strip():
    final_text = user_query.strip()

# ---------- LLM CEVABI ----------
if final_text:
    current["messages"].append({"role": "user", "content": final_text})

    system_prompt = (
        f"You are AIVA, a professional English mentor. Adapt to {st.session_state.level} level. "
        "Give natural and short answers without any special formatting. "
        "If the user makes grammar/word mistakes, gently correct them briefly, "
        "and end your response with [MISTAKES: N] where N is the count of mistakes in the user's message (0 if none)."
    )

    messages = [{"role": "system", "content": system_prompt}] + [
        {"role": m["role"], "content": m["content"]}
        for m in current["messages"][-11:]
    ]

    try:
        with st.spinner("AIVA düşünüyor..."):
            raw_ans = chat_completion(messages)

        mistake_count = 0
        ans = raw_ans
        if "[MISTAKES:" in raw_ans:
            start = raw_ans.rfind("[MISTAKES:")
            end = raw_ans.find("]", start)
            if end != -1:
                num_part = "".join(ch for ch in raw_ans[start:end + 1] if ch.isdigit())
                if num_part:
                    mistake_count = int(num_part)
                ans = (raw_ans[:start] + raw_ans[end + 1:]).strip()

        if not ans:
            raise ValueError("Model boş cevap döndürdü, tekrar dene.")

        current["stats"]["total_words"] += len(final_text.split())
        current["stats"]["mistakes"] += mistake_count
        current["messages"].append({"role": "assistant", "content": ans})
        if current["title"] == "New Chat":
            current["title"] = final_text[:40] + ("..." if len(final_text) > 40 else "")

        st.session_state.pending_tts = ans
        st.rerun()

    except Exception as e:
        current["messages"].pop()  # cevapsız mesaj geçmişte kalmasın
        st.error(explain_error(e))

# ---------- TTS ----------
if st.session_state.pending_tts:
    try:
        mp3_fp = io.BytesIO()
        gTTS(text=st.session_state.pending_tts, lang="en").write_to_fp(mp3_fp)
        st.session_state.audio_queue = mp3_fp.getvalue()
    except Exception:
        st.session_state.audio_queue = None
    finally:
        st.session_state.pending_tts = None
        st.rerun()
