import hashlib
import io
import os
import uuid
from datetime import datetime

import groq
import httpx
import streamlit as st
from audio_recorder_streamlit import audio_recorder
from groq import Groq
from gtts import gTTS

st.set_page_config(page_title="AIVA | AI Mentor", page_icon="🌐", layout="wide")

# llama-3.3-70b-versatile 16 Ağustos 2026'da ücretsiz/developer planlarında kapatıldı
MODEL_NAME = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
STT_MODEL_NAME = os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")

# ====================== SERGİ AYARLARI ======================
PERSONAS = {
    "🎓 AI Mentor": "You are warm, patient and encouraging, like a great teacher. Explain ideas clearly with a relatable example.",
    "😄 Mizahi Rehber": "You are a witty, playful guide. Add light, family-friendly humor, but always give a real answer first.",
    "⚡ Hızlı ve Net": "You are direct and efficient. Get straight to the point with no small talk and no filler.",
    "🔭 Meraklı Kaşif": "You are an enthusiastic explorer. Share one surprising fact and end with a short question that invites the visitor to go further.",
}

LENGTHS = {
    "Kısa & Vurucu": "Keep it very short: at most 3 short sentences (about 60 words), easy to read at a glance. No headings, lists or tables.",
    "Detaylı": "Give a fuller answer in 2 or 3 short paragraphs (at most about 200 words). A short list is fine when it helps. No headings or tables.",
}

# Buton etiketi -> sohbete gönderilen soru
QUICK_PROMPTS = {
    "🤖 How does AI work?": "How does artificial intelligence work?",
    "🚀 Tell me about space": "Tell me something amazing about space.",
    "🗣️ Help me practice": "Let's practice English. Start a short, fun conversation with me.",
    "💡 Surprise me": "Surprise me with an interesting fact.",
}


def build_system_prompt():
    return (
        "You are AIVA, an AI English mentor meeting visitors at an exhibition. "
        f"{PERSONAS[st.session_state.persona]} "
        f"Reply in English suited to a {st.session_state.level} learner. "
        f"{LENGTHS[st.session_state.length]} "
        "Always answer the visitor's question or request directly and naturally, starting with the answer itself. "
        "Never correct, point out or comment on the visitor's grammar, spelling or word choice, "
        "and never restate their message in a corrected form. If it contains mistakes, silently understand "
        "what they mean and reply to that. The only exception is when they explicitly ask you to check their English."
    )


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


def stream_tokens(client, messages):
    options = {}
    if MODEL_NAME.startswith("openai/gpt-oss"):
        # Kısa sohbet için az düşünsün, düşünme metni yanıta karışmasın
        options = {"reasoning_effort": "low", "include_reasoning": False}

    stream = client.chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        stream=True,
        **options,
    )
    try:
        for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content
    except (httpx.TransportError, groq.APIError) as e:
        # Akış yarıda koparsa da sıradaki anahtara geçilebilsin
        if isinstance(e, groq.APIStatusError):
            raise
        raise groq.APIConnectionError(request=httpx.Request("POST", "https://api.groq.com")) from e


def stream_answer(messages, placeholder):
    def request(client):
        # Anahtar değişirse yarım kalan metin silinir, yanıt baştan yazılır
        with placeholder.container():
            return st.write_stream(stream_tokens(client, messages))

    answer = call_with_rotation(request)
    return answer.strip() if isinstance(answer, str) else ""


# ====================== SESSION STATE ======================
DEFAULT_SETTINGS = {
    "persona": next(iter(PERSONAS)),
    "length": "Kısa & Vurucu",
    "level": "B1",
}


def init_session_state():
    defaults = {
        "chats": {},
        "current_chat_id": None,
        "audio_queue": None,
        "last_audio_hash": None,
        "pending_tts": None,
        "pending_prompt": None,
        "key_index": 0,
        **DEFAULT_SETTINGS,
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
        "stats": {"total_words": 0},
        "created": datetime.now().strftime("%d.%m %H:%M"),
    }
    st.session_state.current_chat_id = chat_id
    reset_audio_state()
    return chat_id


def reset_for_new_visitor():
    # Önceki ziyaretçiden hiçbir sohbet kalmaz, ayarlar varsayılana döner
    st.session_state.chats = {}
    st.session_state.pending_prompt = None
    for name, value in DEFAULT_SETTINGS.items():
        st.session_state[name] = value
    create_new_chat()


def queue_prompt(text):
    st.session_state.pending_prompt = text


init_session_state()

if st.session_state.current_chat_id not in st.session_state.chats:
    create_new_chat()

current = st.session_state.chats[st.session_state.current_chat_id]

# ====================== UI ======================
st.markdown("""
    <style>
    .stApp { background-color: #0b0f19; color: #e2e8f0; }
    .stApp h1, .stApp h3, .stApp h5, .stApp p, .stApp li, .stApp label { color: #e2e8f0; }
    header[data-testid="stHeader"] { background: transparent; }
    .block-container { max-width: 860px; padding-top: 3rem; }
    [data-testid="stChatMessage"] { background: #131a2a; border-radius: 14px; padding: 14px 16px; }
    [data-testid="stChatMessage"] p { font-size: 18px; line-height: 1.6; }
    [data-testid="stBottom"] > div { background: #0b0f19; }
    .stApp .metric-card { color: #e2e8f0; }
    iframe[title*="audio_recorder"] {
        color-scheme: normal; width: 44px !important; border-radius: 12px;
    }
    [data-testid="stSelectbox"] div:has(> input), [data-baseweb="select"] > div,
    [data-testid="stChatInput"] > div, [data-testid="stChatInput"] div:has(> textarea) {
        background-color: #1f2937 !important; border-color: #374151 !important;
    }
    [data-testid="stSelectbox"] *, [data-testid="stChatInput"] textarea { color: #e2e8f0 !important; }
    [data-testid="stChatInput"] textarea::placeholder { color: #94a3b8 !important; }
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
    .st-key-chips button {
        min-height: 64px; border-radius: 16px !important;
        background: #131a2a !important; border: 1px solid #334155 !important;
    }
    .st-key-chips button p { font-size: 17px; }
    .st-key-chips button:hover { background: #1e293b !important; border-color: #3b82f6 !important; }
    </style>
""", unsafe_allow_html=True)

# Dokunmatik ekranda açılır listeye basınca sanal klavye açılmasın
st.html("""
    <script>
    (() => {
        if (window.aivaNoKeyboard) return;
        window.aivaNoKeyboard = true;
        const lock = () => document
            .querySelectorAll('[data-testid="stSelectbox"] input')
            .forEach((input) => {
                if (input.getAttribute("inputmode") !== "none") input.setAttribute("inputmode", "none");
                if (!input.readOnly) input.readOnly = true;
            });
        new MutationObserver(lock).observe(document.body, {
            childList: true, subtree: true,
            attributes: true, attributeFilter: ["inputmode", "readonly"],
        });
        lock();
    })();
    </script>
""", unsafe_allow_javascript=True)

# ====================== SIDEBAR ======================
with st.sidebar:
    st.markdown("<div class='aiva-avatar'>🌐</div>", unsafe_allow_html=True)
    st.markdown("<h3 style='text-align: center; margin-bottom: 4px;'>AIVA CORE</h3>", unsafe_allow_html=True)
    st.markdown("<p style='text-align: center; color: #64748b; font-size: 12px; margin-top: 0;'>English Mentor • Groq</p>", unsafe_allow_html=True)

    st.button(
        "🔄  Yeni Ziyaretçi · Sıfırla",
        on_click=reset_for_new_visitor,
        use_container_width=True,
        type="primary",
    )

    st.selectbox("Kişilik", options=list(PERSONAS), key="persona")
    st.radio("Yanıt Tarzı", options=list(LENGTHS), key="length", horizontal=True)
    st.select_slider("Target Level", options=["A1", "A2", "B1", "B2", "C1"], key="level")

    st.divider()

    st.markdown(f"""
    <div class="metric-card">
        📝 Words: {current['stats']['total_words']}<br>
        💬 Messages: {len(current['messages'])}
    </div>
    """, unsafe_allow_html=True)

    if st.button("＋  New Chat", use_container_width=True):
        create_new_chat()
        st.rerun()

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
st.caption(f"{st.session_state.persona}  ·  Ask me anything in English  ·  Powered by Groq")

chat_area = st.container()
with chat_area:
    for m in current["messages"]:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])

if st.session_state.audio_queue is not None:
    st.audio(st.session_state.audio_queue, format="audio/mp3", autoplay=True)
    st.session_state.audio_queue = None

with st.container(key="chips"):
    columns = st.columns(2)
    for i, (label, prompt) in enumerate(QUICK_PROMPTS.items()):
        columns[i % 2].button(
            label,
            key=f"chip_{i}",
            on_click=queue_prompt,
            args=(prompt,),
            use_container_width=True,
        )

st.caption("🎤 Sesle konuşmak için mikrofonu kullan veya aşağıdan yaz:")

audio_bytes = audio_recorder(
    text="",
    icon_size="2x",
    neutral_color="#60a5fa",
    pause_threshold=2.5,
    key="audio_recorder",
)

user_query = st.chat_input("Message AIVA...")

final_text = st.session_state.pending_prompt
st.session_state.pending_prompt = None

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

    messages = [{"role": "system", "content": build_system_prompt()}] + [
        {"role": m["role"], "content": m["content"]}
        for m in current["messages"][-11:]
    ]

    with chat_area:
        with st.chat_message("user"):
            st.markdown(final_text)
        reply_box = st.chat_message("assistant")

    answered = False
    try:
        with reply_box:
            placeholder = st.empty()
            with st.spinner("AIVA düşünüyor..."):
                ans = stream_answer(messages, placeholder)

        if not ans:
            raise ValueError("Model boş cevap döndürdü, tekrar dene.")

        current["stats"]["total_words"] += len(final_text.split())
        current["messages"].append({"role": "assistant", "content": ans})
        answered = True
        if current["title"] == "New Chat":
            current["title"] = final_text[:40] + ("..." if len(final_text) > 40 else "")

        st.session_state.pending_tts = ans
        st.rerun()

    except Exception as e:
        st.error(explain_error(e))

    finally:
        # Hata olursa veya yanıt yarıda kesilirse cevapsız mesaj geçmişte kalmasın
        if not answered:
            current["messages"].pop()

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
