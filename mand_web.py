import hashlib
import io
import os
import uuid
from datetime import datetime
from audio_recorder_streamlit import audio_recorder
from gtts import gTTS
from openai import OpenAI
import streamlit as st

# ====================== GEMINI CLIENT ======================
def get_client():
    api_key = (
        st.secrets.get("GEMINI_API_KEY")
        or os.getenv("GEMINI_API_KEY")
        or ""
    )
    if not api_key:
        st.error("GEMINI_API_KEY bulunamadı! secrets.toml dosyasını kontrol et.")
        st.stop()

    return OpenAI(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        api_key=api_key
    )

# Google GenAI client (STT için)
def get_genai_client():
    api_key = (
        st.secrets.get("GEMINI_API_KEY")
        or os.getenv("GEMINI_API_KEY")
        or ""
    )
    if not api_key:
        return None
    try:
        from google import genai
        return genai.Client(api_key=api_key)
    except ImportError:
        st.warning("`google-genai` yüklü değil. `pip install google-genai` yap.")
        return None

MODEL_NAME = "gemini-2.0-flash"

# ====================== SESSION STATE ======================
def init_session_state():
    if "chats" not in st.session_state:
        st.session_state.chats = {}
    if "current_chat_id" not in st.session_state:
        st.session_state.current_chat_id = None
    if "audio_queue" not in st.session_state:
        st.session_state.audio_queue = None
    if "last_audio_hash" not in st.session_state:
        st.session_state.last_audio_hash = None
    if "pending_tts" not in st.session_state:
        st.session_state.pending_tts = None
    if "level" not in st.session_state:
        st.session_state.level = "B1"

init_session_state()

def create_new_chat():
    chat_id = str(uuid.uuid4())[:8]
    st.session_state.chats[chat_id] = {
        "title": "New Chat",
        "messages": [],
        "stats": {"total_words": 0, "mistakes": 0},
        "created": datetime.now().strftime("%d.%m %H:%M")
    }
    st.session_state.current_chat_id = chat_id
    st.session_state.audio_queue = None
    st.session_state.last_audio_hash = None
    st.session_state.pending_tts = None
    return chat_id

if st.session_state.current_chat_id is None or st.session_state.current_chat_id not in st.session_state.chats:
    create_new_chat()

current = st.session_state.chats[st.session_state.current_chat_id]

# ====================== UI ======================
st.set_page_config(page_title="AIVA | AI Mentor", page_icon="🌐", layout="wide")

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
    st.markdown("<p style='text-align: center; color: #64748b; font-size: 12px; margin-top: 0;'>English Mentor • Gemini</p>", unsafe_allow_html=True)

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
        st.session_state.audio_queue = None
        st.session_state.last_audio_hash = None
        st.session_state.pending_tts = None
        st.rerun()

    st.divider()
    st.markdown("##### Recent Chats")

    sorted_chats = sorted(
        st.session_state.chats.items(),
        key=lambda x: x[1]["created"],
        reverse=True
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
                help=f"Created: {chat['created']}"
            ):
                st.session_state.current_chat_id = chat_id
                st.session_state.audio_queue = None
                st.session_state.last_audio_hash = None
                st.session_state.pending_tts = None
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
st.caption(f"**{current['title']}**  ·  {current['created']}  ·  Powered by Gemini")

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
    key="audio_recorder"
)

user_query = st.chat_input("Message AIVA...")

final_text = None

# ---------- SES → METİN (STT) ----------
if audio_bytes is not None:
    audio_hash = hashlib.md5(audio_bytes).hexdigest()

    if audio_hash != st.session_state.last_audio_hash:
        st.session_state.last_audio_hash = audio_hash

        genai_client = get_genai_client()
        if genai_client:
            try:
                from google.genai import types

                with st.spinner("Sesini dinliyorum..."):
                    response = genai_client.models.generate_content(
                        model="gemini-2.0-flash",
                        contents=[
                            "Transcribe the spoken English exactly. Output ONLY the transcribed text, nothing else. If the audio is silent or unclear, return an empty string.",
                            types.Part.from_bytes(
                                data=audio_bytes,
                                mime_type="audio/wav"
                            )
                        ]
                    )
                    transcribed = (response.text or "").strip()

                if transcribed:
                    final_text = transcribed
                    st.toast(f"🎤 Duyduğum: {transcribed[:60]}{'...' if len(transcribed) > 60 else ''}", icon="🗣️")
                else:
                    st.warning("Ses algılanamadı veya çok kısa.")
            except Exception as e:
                st.error(f"Ses tanıma hatası: {e}")
        else:
            st.error("google-genai kütüphanesi yok. Terminalde çalıştır: `pip install google-genai`")

# ---------- YAZILI MESAJ ----------
if user_query and user_query.strip():
    final_text = user_query.strip()

# ---------- LLM CEVABI ----------
if final_text:
    current["stats"]["total_words"] += len(final_text.split())
    current["messages"].append({"role": "user", "content": final_text})

    if current["title"] == "New Chat":
        current["title"] = final_text[:40] + ("..." if len(final_text) > 40 else "")

    system_prompt = (
        f"You are AIVA, a professional English mentor. Adapt to {st.session_state.level} level. "
        "Give natural and short answers without any special formatting. "
        "If the user makes grammar/word mistakes, gently correct them briefly, "
        "and end your response with [MISTAKES: N] where N is the count of mistakes in the user's message (0 if none)."
    )

    api_messages = [{"role": "system", "content": system_prompt}] + current["messages"][-10:]

    try:
        client = get_client()
        with st.spinner("AIVA düşünüyor..."):
            res = client.chat.completions.create(
                model=MODEL_NAME,
                messages=api_messages,
                timeout=25.0,
            )
        raw_ans = res.choices[0].message.content or ""

        mistake_count = 0
        ans = raw_ans
        if "[MISTAKES:" in raw_ans:
            start = raw_ans.rfind("[MISTAKES:")
            end = raw_ans.find("]", start)
            if end != -1:
                tag = raw_ans[start:end + 1]
                num_part = "".join(ch for ch in tag if ch.isdigit())
                if num_part:
                    mistake_count = int(num_part)
                ans = (raw_ans[:start] + raw_ans[end + 1:]).strip()

        current["stats"]["mistakes"] += mistake_count
        current["messages"].append({"role": "assistant", "content": ans})

        if ans:
            st.session_state.pending_tts = ans

        st.rerun()

    except Exception as e:
        st.error(f"Hata: {e}")

# ---------- TTS ----------
if st.session_state.pending_tts:
    try:
        mp3_fp = io.BytesIO()
        tts = gTTS(text=st.session_state.pending_tts, lang="en")
        tts.write_to_fp(mp3_fp)
        mp3_fp.seek(0)
        st.session_state.audio_queue = mp3_fp.read()
    except Exception:
        st.session_state.audio_queue = None
    finally:
        st.session_state.pending_tts = None
        st.rerun()
