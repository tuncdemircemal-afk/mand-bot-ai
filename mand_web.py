import hashlib
import io
import os
import uuid
from datetime import datetime
from audio_recorder_streamlit import audio_recorder
from gtts import gTTS
from openai import OpenAI
import streamlit as st

# --- CONFIG ---
API_KEY = (
    st.secrets.get("GROQ_API_KEY")
    or os.getenv("GROQ_API_KEY")
    or ""
)

client = OpenAI(base_url="https://api.groq.com/openai/v1", api_key=API_KEY)

# --- SESSION STATE ---
def init_session_state():
    if "chats" not in st.session_state:
        st.session_state.chats = {}          # {chat_id: {title, messages, stats, created}}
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

# İlk açılışta bir chat oluştur
if st.session_state.current_chat_id is None or st.session_state.current_chat_id not in st.session_state.chats:
    create_new_chat()

current = st.session_state.chats[st.session_state.current_chat_id]

# --- UI DESIGN ---
st.set_page_config(page_title="AIVA | AI Mentor", page_icon="🌐", layout="wide")

st.markdown("""
    <style>
    .stApp { background-color: #0b0f19; color: #e2e8f0; }
    .stSidebar { background-color: #111827 !important; border-right: 1px solid #1f2937; }
    .metric-card {
        background: linear-gradient(135deg, #1e293b 0%, #0f172a 100%);
        padding: 15px; border-radius: 12px; border: 1px solid #3b82f6; margin-bottom: 10px;
    }
    .aiva-avatar {
        width: 60px; height: 60px; background: radial-gradient(circle, #3b82f6 0%, #1d4ed8 100%);
        border-radius: 50%; margin: 0 auto 10px; display: flex; align-items: center; justify-content: center;
        box-shadow: 0 0 15px rgba(59, 130, 246, 0.5); font-size: 30px;
    }
    .chat-item {
        padding: 8px 12px;
        margin: 4px 0;
        border-radius: 8px;
        cursor: pointer;
        border: 1px solid transparent;
    }
    .chat-item:hover {
        background-color: #1e293b;
        border-color: #3b82f6;
    }
    .chat-item.active {
        background-color: #1e3a5f;
        border-color: #3b82f6;
    }
    </style>
""", unsafe_allow_html=True)

# --- SIDEBAR ---
with st.sidebar:
    st.markdown("<div class='aiva-avatar'>🌐</div>", unsafe_allow_html=True)
    st.markdown("<h3 style='text-align: center;'>AIVA CORE</h3>", unsafe_allow_html=True)

    if st.button("➕ New Chat", use_container_width=True, type="primary"):
        create_new_chat()
        st.rerun()

    st.session_state.level = st.select_slider(
        "Target Level",
        options=["A1", "A2", "B1", "B2", "C1"],
        value=st.session_state.level,
    )

    st.divider()

    # Mevcut chat istatistikleri
    st.markdown(f"""
    <div class="metric-card">
        📝 Words: {current['stats']['total_words']}<br>
        ⚠️ Mistakes: {current['stats']['mistakes']}
    </div>
    """, unsafe_allow_html=True)

    if st.button("🔄 Reset This Chat", use_container_width=True):
        current["messages"] = []
        current["stats"] = {"total_words": 0, "mistakes": 0}
        current["title"] = "New Chat"
        st.session_state.audio_queue = None
        st.session_state.last_audio_hash = None
        st.session_state.pending_tts = None
        st.rerun()

    st.divider()
    st.markdown("### 💬 Chats")

    # Chat listesi (en yeniden eskiye)
    sorted_chats = sorted(
        st.session_state.chats.items(),
        key=lambda x: x[1]["created"],
        reverse=True
    )

    for chat_id, chat in sorted_chats:
        is_active = chat_id == st.session_state.current_chat_id
        col1, col2 = st.columns([0.85, 0.15])

        with col1:
            label = chat["title"][:28] + ("..." if len(chat["title"]) > 28 else "")
            if st.button(
                f"{'▶ ' if is_active else '  '}{label}",
                key=f"chat_{chat_id}",
                use_container_width=True,
                type="primary" if is_active else "secondary"
            ):
                st.session_state.current_chat_id = chat_id
                st.session_state.audio_queue = None
                st.session_state.last_audio_hash = None
                st.session_state.pending_tts = None
                st.rerun()

        with col2:
            if st.button("🗑️", key=f"del_{chat_id}", help="Delete chat"):
                del st.session_state.chats[chat_id]
                if st.session_state.current_chat_id == chat_id:
                    # Silinen chat aktifse yeni aç
                    if st.session_state.chats:
                        st.session_state.current_chat_id = next(iter(st.session_state.chats))
                    else:
                        create_new_chat()
                st.rerun()

# --- CHAT DISPLAY ---
st.title("AIVA Intelligence")
st.caption(f"Current: **{current['title']}**  •  {current['created']}")

for m in current["messages"]:
    with st.chat_message(m["role"]):
        st.markdown(m["content"])

# Audio oynat
if st.session_state.audio_queue is not None:
    st.audio(st.session_state.audio_queue, format="audio/mp3", autoplay=True)
    st.session_state.audio_queue = None

# --- INPUT AREA ---
st.divider()
st.caption("Sesle konuşmak için mikrofonu kullan veya aşağıdan yaz:")

audio_bytes = audio_recorder(
    text="",
    icon_size="2x",
    pause_threshold=3.0,
    key="audio_recorder",
)

user_query = st.chat_input("Message AIVA...")

final_text = None

# Ses girişi
if audio_bytes:
    h = hashlib.md5(audio_bytes).hexdigest()
    if st.session_state.last_audio_hash != h:
        st.session_state.last_audio_hash = h
        try:
            with st.spinner("Ses yazıya çevriliyor..."):
                trans = client.audio.transcriptions.create(
                    file=("audio.wav", audio_bytes),
                    model="whisper-large-v3",
                    response_format="text",
                    timeout=20.0,
                )
            if isinstance(trans, str) and trans.strip():
                final_text = trans.strip()
        except Exception as e:
            st.error(f"Ses yazıya çevrilemedi: {e}")

# Yazı girişi
if user_query and user_query.strip():
    final_text = user_query.strip()

# Mesaj işleme
if final_text:
    current["stats"]["total_words"] += len(final_text.split())
    current["messages"].append({"role": "user", "content": final_text})

    # İlk mesajsa başlık yap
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
        with st.spinner("AIVA düşünüyor..."):
            res = client.chat.completions.create(
                model="openai/gpt-oss-20b",
                messages=api_messages,
                timeout=15.0,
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
        if "429" in str(e):
            st.warning("Whoa! Too many requests. Take a deep breath and try in 5 seconds.")
        else:
            st.error(f"Connection glitch: {e}")

# TTS oluştur (rerun sonrası)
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
