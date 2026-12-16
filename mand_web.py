import hashlib
import io
import os
import threading
import time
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


# ====================== ROLEPLAY SENARYOLARI ======================
# kimlik: (buton etiketi, yapay zekanın karakteri, sahne, ziyaretçinin hedefi)
SCENARIOS = {
    "seat": ("✈️ Koltuğumda biri oturuyor", "a passenger who is sitting in the visitor's seat and believes it is theirs",
             "Boarding a plane.", "politely get their seat back"),
    "hotel": ("🏨 Otelde oda değişikliği", "a hotel receptionist",
              "The front desk of a busy hotel.", "check a reservation or ask for a different room"),
    "food": ("🍝 Yanlış gelen yemek", "a waiter who has just brought the wrong dish",
             "A table in a restaurant.", "politely but clearly get the right dish"),
    "directions": ("🗺️ Yurt dışında kayboldum", "a friendly local passer-by",
                   "A street in a city the visitor does not know.", "ask for directions and understand them"),
    "interview": ("💼 İş görüşmesi: ilk 30 saniye", "an interviewer for an internship",
                  "A job interview that is just starting.", "introduce themselves briefly and confidently"),
    "late": ("⏰ Geç kaldım, özür diliyorum", "a colleague who has been waiting for 20 minutes",
             "A meeting that started without the visitor.", "apologize and get things back on track"),
    "return": ("📦 Bozuk ürün iadesi", "a shop assistant who first asks for details and the receipt",
               "The returns desk of an electronics shop.", "get a refund or an exchange for a faulty product"),
    "smalltalk": ("🤝 Etkinlikte sohbet başlatma", "another guest standing alone near an exhibition stand",
                  "A technology exhibition.", "start and keep up a friendly conversation"),
    "budget": ("💸 Pahalı teklifi reddetme", "a friend who is excited about an expensive weekend trip",
               "Two friends making plans at a cafe.", "say no kindly without hurting the friend"),
    "baggage": ("🧳 Bagaj / check-in sorunu", "an airline agent at the check-in desk",
                "An airport, with a problem with the visitor's bag or booking.", "solve the problem before the flight leaves"),
    "angry": ("😤 Sinirli müşteri", "an upset but never abusive customer whose order is very late",
              "A customer service counter where the visitor works.", "stay calm and offer a solution"),
    "pitch": ("🚀 Projemi 30 saniyede savun", "a curious but sceptical investor",
              "A short pitch at a startup event.", "present their idea persuasively and answer a tough question"),
    "doctor": ("🩺 Eczanede derdimi anlatma", "a pharmacist who asks simple questions and suggests seeing a doctor when needed",
               "A pharmacy abroad; the visitor has a mild cold.", "describe how they feel and understand the advice"),
    "taxi": ("🚕 Takside rota ve ücret", "a chatty taxi driver",
             "A taxi outside a train station.", "give the destination and agree on the route and fare"),
}

ROLEPLAY_KICKOFF = "Start the scene now."


def build_system_prompt(scenario=None):
    if scenario:
        _, character, scene, goal = SCENARIOS[scenario]
        return (
            "You are running an English speaking roleplay with a visitor at an exhibition. "
            f"You play {character}. Scene: {scene} The visitor's goal is to {goal}. "
            f"Use English suited to a {st.session_state.level} learner. "
            "In your first message only, set the scene in one short sentence written in italics, "
            "then say your first line in character. After that, reply only as your character, "
            "in 1 to 3 short sentences, react naturally to what the visitor says and never speak for them. "
            "Stay in character and keep it realistic and family-friendly. "
            "Never correct, point out or comment on the visitor's grammar, spelling or word choice. "
            "If their meaning is unclear, ask again the way your character would. "
            "When the goal is reached, close the scene warmly."
        )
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


# ====================== UZAKTAN MİKROFON (ORTAK KUYRUK) ======================
@st.cache_resource
def get_mailbox():
    # Sunucu belleğinde tüm oturumların (telefon + tablet) paylaştığı tek kutu
    return {"id": 0, "text": "", "lock": threading.Lock()}


def push_remote():
    # Telefondaki gizli alana düşen metni ortak kutuya yazar
    text = (st.session_state.mic_bridge or "").strip()
    st.session_state.mic_bridge = ""
    if text:
        box = get_mailbox()
        with box["lock"]:
            box["id"] = time.time_ns()
            box["text"] = text[:500]
        st.session_state.mic_last_sent = text[:500]


@st.fragment(run_every=1.5)
def remote_mic_listener():
    # Tabletin tamamını yenilemeden kutuyu yoklar; yeni metin varsa sohbete gönderir
    box = get_mailbox()
    with box["lock"]:
        msg_id, text = box["id"], box["text"]
    if msg_id != st.session_state.remote_seen:
        st.session_state.remote_seen = msg_id
        if text:
            st.session_state.pending_prompt = text
            st.session_state.remote_note = text
            st.rerun()


def init_session_state():
    defaults = {
        "remote_seen": get_mailbox()["id"],  # sayfa açılınca eski mesaj tekrar gönderilmez
        "remote_note": None,
        "chats": {},
        "current_chat_id": None,
        "audio_queue": None,
        "last_audio_hash": None,
        "pending_tts": None,
        "pending_prompt": None,
        "key_index": 0,
        "pending_start": False,
        "show_scenarios": False,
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
        "scenario": None,
        "created": datetime.now().strftime("%d.%m %H:%M"),
    }
    st.session_state.current_chat_id = chat_id
    reset_audio_state()
    return chat_id


def reset_for_new_visitor():
    # Önceki ziyaretçiden hiçbir sohbet kalmaz, ayarlar varsayılana döner
    st.session_state.chats = {}
    st.session_state.pending_prompt = None
    st.session_state.pending_start = False
    st.session_state.show_scenarios = False
    for name, value in DEFAULT_SETTINGS.items():
        st.session_state[name] = value
    create_new_chat()


def queue_prompt(text):
    st.session_state.pending_prompt = text


def toggle_scenarios():
    st.session_state.show_scenarios = not st.session_state.show_scenarios


def start_scenario(scenario):
    # Boş sohbet varsa onu kullan; yoksa mevcut sohbeti bozmadan yenisini aç
    chat = st.session_state.chats.get(st.session_state.current_chat_id)
    if chat is None or chat["messages"]:
        create_new_chat()
        chat = st.session_state.chats[st.session_state.current_chat_id]
    chat["scenario"] = scenario
    chat["title"] = SCENARIOS[scenario][0]
    reset_audio_state()
    st.session_state.show_scenarios = False
    st.session_state.pending_start = True


def restart_scenario():
    chat = st.session_state.chats[st.session_state.current_chat_id]
    chat["messages"] = []
    reset_audio_state()
    st.session_state.pending_start = True


def back_to_free_chat():
    free = [cid for cid, c in st.session_state.chats.items() if not c["scenario"]]
    if free:
        st.session_state.current_chat_id = free[-1]
        reset_audio_state()
    else:
        create_new_chat()
    st.session_state.show_scenarios = False


init_session_state()

# ====================== TELEFON: UZAKTAN MİKROFON SAYFASI (?mic=1) ======================
if st.query_params.get("mic") == "1":
    st.markdown("""<style>
    .stApp { background-color: #0b0f19; color: #e2e8f0; }
    header[data-testid="stHeader"], [data-testid="stSidebar"], [data-testid="stExpandSidebarButton"],
    [data-testid="stToolbar"], footer { display: none !important; }
    .block-container { max-width: 520px; padding: 1.2rem 1rem 2rem; }
    .st-key-mic_bridge { position: fixed; left: -9999px; top: 0; width: 1px; height: 1px; opacity: 0; overflow: hidden; }
    .mic-wrap { display: flex; flex-direction: column; align-items: center; gap: 18px; text-align: center; }
    .mic-wrap h1 { font-size: 1.8rem; margin: 0; color: #f8fafc; }
    .mic-lang { display: flex; gap: 10px; }
    .mic-lang button { min-width: 84px; min-height: 52px; font-size: 20px; font-weight: 700; border-radius: 14px;
        border: 1px solid #334155; background: #131a2a; color: #e2e8f0; touch-action: manipulation; }
    .mic-lang button.on { background: #1d4ed8; border-color: #3b82f6; }
    #aiva-mic-btn { width: min(78vw, 340px); height: min(78vw, 340px); border-radius: 50%; border: 6px solid #3b82f6;
        background: radial-gradient(circle, #3b82f6 0%, #1d4ed8 100%); color: #fff; font-size: 30px; font-weight: 800;
        line-height: 1.3; box-shadow: 0 0 40px rgba(59,130,246,.5); touch-action: manipulation; cursor: pointer; }
    #aiva-mic-btn.live { background: radial-gradient(circle, #ef4444 0%, #b91c1c 100%); border-color: #fca5a5;
        box-shadow: 0 0 50px rgba(239,68,68,.6); }
    #aiva-mic-status { min-height: 4.2em; font-size: 22px; line-height: 1.4; color: #e2e8f0; word-break: break-word; }
    .mic-actions { display: flex; gap: 12px; }
    .mic-actions button { min-width: 140px; min-height: 58px; font-size: 20px; font-weight: 700; border-radius: 14px;
        border: 1px solid #334155; background: #131a2a; color: #e2e8f0; touch-action: manipulation; }
    #aiva-mic-send { background: #15803d; border-color: #22c55e; }
    </style>""", unsafe_allow_html=True)

    st.text_input("mic_bridge", key="mic_bridge", on_change=push_remote, label_visibility="collapsed")
    st.markdown(
        '<div class="mic-wrap"><h1>🎙️ Uzaktan Mikrofon</h1>'
        '<div class="mic-lang"><button type="button" data-lang="en-US" class="on">EN</button>'
        '<button type="button" data-lang="tr-TR">TR</button></div>'
        '<button type="button" id="aiva-mic-btn">🎙️<br>KONUŞ</button>'
        '<div id="aiva-mic-status">Basıp konuş, tekrar basınca bitir.</div>'
        '<div class="mic-actions" id="aiva-mic-actions" style="display:none">'
        '<button type="button" id="aiva-mic-send">✅ Gönder</button>'
        '<button type="button" id="aiva-mic-cancel">✖ İptal</button></div></div>',
        unsafe_allow_html=True,
    )
    if st.session_state.get("mic_last_sent"):
        st.caption(f"Son gönderilen: {st.session_state.mic_last_sent}")

    st.html("""
    <script>
    (() => {
        if (window.aivaMicInit) return;
        window.aivaMicInit = true;
        const $ = (id) => document.getElementById(id);
        const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
        let lang = "en-US", rec = null, listening = false, finalText = "", timer = null;

        const status = (t) => { const el = $("aiva-mic-status"); if (el) el.textContent = t; };
        const actions = (show) => { const el = $("aiva-mic-actions"); if (el) el.style.display = show ? "flex" : "none"; };
        const setLive = (on) => {
            listening = on;
            const b = $("aiva-mic-btn");
            if (b) { b.classList.toggle("live", on); b.innerText = on ? "🔴\\nDİNLİYORUM" : "🎙️\\nKONUŞ"; }
        };

        function send(text) {
            clearTimeout(timer);
            text = (text || "").trim();
            const input = document.querySelector(".st-key-mic_bridge input");
            if (!text || !input) { status("Gönderilemedi, sayfayı yenile."); return false; }
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
            setter.call(input, text);
            input.dispatchEvent(new Event("input", { bubbles: true }));
            input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
            status("✅ Gönderildi: " + text);
            actions(false);
            finalText = "";
            return true;
        }
        window.aivaMicSend = send;

        function finish() {
            setLive(false);
            const text = finalText.trim();
            if (!text) { status("Ses duyulmadı, tekrar dene."); actions(false); return; }
            status("“" + text + "”  — 1.5 sn sonra gönderilecek");
            actions(true);
            timer = setTimeout(() => send(text), 1500);
        }

        function start() {
            if (!SR) { status("Bu tarayıcı ses tanımayı desteklemiyor. Android'de Chrome, iPhone'da Safari kullan."); return; }
            clearTimeout(timer); actions(false); finalText = "";
            rec = new SR();
            rec.lang = lang; rec.interimResults = true; rec.continuous = false;
            rec.onresult = (e) => {
                let fin = "", interim = "";
                for (let i = 0; i < e.results.length; i++) {
                    (e.results[i].isFinal ? (fin += e.results[i][0].transcript) : (interim += e.results[i][0].transcript));
                }
                finalText = fin || interim;
                status(finalText);
            };
            rec.onerror = (e) => { setLive(false); status(e.error === "not-allowed" ? "Mikrofon izni verilmedi." : "Hata: " + e.error); };
            rec.onend = () => { if (listening) finish(); };
            try { rec.start(); setLive(true); status("Dinliyorum…"); } catch (err) { status("Mikrofon başlatılamadı."); }
        }

        document.addEventListener("click", (ev) => {
            const t = ev.target.closest("button");
            if (!t) return;
            if (t.id === "aiva-mic-btn") { listening ? rec.stop() : start(); }
            else if (t.id === "aiva-mic-send") { send(finalText); }
            else if (t.id === "aiva-mic-cancel") { clearTimeout(timer); finalText = ""; actions(false); status("İptal edildi."); }
            else if (t.dataset.lang) {
                lang = t.dataset.lang;
                document.querySelectorAll(".mic-lang button").forEach((b) => b.classList.toggle("on", b === t));
            }
        });
    })();
    </script>
    """, unsafe_allow_javascript=True)
    st.stop()

if st.session_state.current_chat_id not in st.session_state.chats:
    create_new_chat()

current = st.session_state.chats[st.session_state.current_chat_id]

# ====================== UI ======================
st.markdown("""
    <style>
    .stApp { background-color: #0b0f19; color: #e2e8f0; }
    .stApp h1, .stApp h3, .stApp h5, .stApp p, .stApp li, .stApp label { color: #e2e8f0; }
    header[data-testid="stHeader"] { background: transparent; }
    .block-container { max-width: 860px; padding-top: 4.5rem; padding-bottom: 6rem; }
    [data-testid="stBottom"] { padding-bottom: 0.6rem; }
    [data-testid="stChatMessage"] { background: #131a2a; border-radius: 14px; padding: 14px 16px; }
    [data-testid="stChatMessage"] p { font-size: 18px; line-height: 1.6; }
    [data-testid="stBottom"] > div { background: #0b0f19; }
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
    .st-key-scenarios button, .st-key-modebar button {
        min-height: 56px; border-radius: 14px !important;
        background: #131a2a !important; border: 1px solid #334155 !important;
        color: #e2e8f0 !important; touch-action: manipulation;
    }
    .st-key-scenarios button p, .st-key-modebar button p { font-size: 16px; }
    .st-key-scenarios button:hover, .st-key-modebar button:hover {
        background: #1e293b !important; border-color: #3b82f6 !important;
    }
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
    <script>
    (() => {
        // Tablette Streamlit'in küçük oku görünmezse: her zaman görünen büyük menü butonu
        if (document.getElementById("aiva-menu-btn")) return;
        const btn = document.createElement("button");
        btn.id = "aiva-menu-btn";
        btn.type = "button";
        btn.textContent = "☰";
        btn.setAttribute("aria-label", "Menüyü aç / kapat");
        btn.style.cssText = "position:fixed;top:12px;left:12px;z-index:1000002;width:56px;height:56px;" +
            "border-radius:16px;border:1px solid #3b82f6;background:#1d4ed8;color:#fff;font-size:28px;" +
            "line-height:1;cursor:pointer;touch-action:manipulation;box-shadow:0 4px 14px rgba(0,0,0,.45);";
        btn.addEventListener("click", () => {
            const close = document.querySelector('[data-testid="stSidebarCollapseButton"] button');
            const open = document.querySelector('[data-testid="stExpandSidebarButton"]');
            (close || open)?.click();
        });
        document.body.appendChild(btn);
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
scenario = current["scenario"]
remote_mic_listener()
if st.session_state.remote_note:
    st.toast(f"📱 Telefondan: {st.session_state.remote_note[:60]}", icon="🎙️")
    st.session_state.remote_note = None
if scenario:
    st.caption(f"🎭 Roleplay: **{SCENARIOS[scenario][0]}**  ·  Reply in English  ·  Powered by Groq")
else:
    st.caption(f"{st.session_state.persona}  ·  Ask me anything in English  ·  Powered by Groq")

with st.container(key="modebar"):
    columns = st.columns(3 if scenario else 1)
    columns[0].button(
        "✖  Senaryoları Kapat" if st.session_state.show_scenarios else "🎭  Senaryolar",
        on_click=toggle_scenarios,
        use_container_width=True,
    )
    if scenario:
        columns[1].button("↺  Baştan Başlat", on_click=restart_scenario, use_container_width=True)
        columns[2].button("💬  Serbest Sohbet", on_click=back_to_free_chat, use_container_width=True)

if st.session_state.show_scenarios:
    with st.container(key="scenarios"):
        columns = st.columns(2)
        for i, (key, item) in enumerate(SCENARIOS.items()):
            columns[i % 2].button(
                item[0],
                key=f"scenario_{key}",
                on_click=start_scenario,
                args=(key,),
                use_container_width=True,
            )

chat_area = st.container()
with chat_area:
    for m in current["messages"]:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])

if st.session_state.audio_queue is not None:
    st.audio(st.session_state.audio_queue, format="audio/mp3", autoplay=True)
    st.session_state.audio_queue = None

if not scenario and not st.session_state.show_scenarios:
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
elif scenario and not current["messages"]:
    with st.container(key="scenarios_start"):
        st.button("▶  Senaryoyu Başlat", on_click=restart_scenario, type="primary", use_container_width=True)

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
start_scene = st.session_state.pending_start and scenario is not None
st.session_state.pending_start = False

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
if final_text or start_scene:
    if final_text:
        current["messages"].append({"role": "user", "content": final_text})

    messages = [{"role": "system", "content": build_system_prompt(scenario)}]
    if scenario:
        messages.append({"role": "user", "content": ROLEPLAY_KICKOFF})
    messages += [
        {"role": m["role"], "content": m["content"]}
        for m in current["messages"][-11:]
    ]

    with chat_area:
        if final_text:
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

        current["messages"].append({"role": "assistant", "content": ans})
        answered = True
        if current["title"] == "New Chat" and final_text:
            current["title"] = final_text[:40] + ("..." if len(final_text) > 40 else "")

        st.session_state.pending_tts = ans
        st.rerun()

    except Exception as e:
        st.error(explain_error(e))

    finally:
        # Hata olursa veya yanıt yarıda kesilirse cevapsız mesaj geçmişte kalmasın
        if not answered and final_text:
            current["messages"].pop()

# ---------- TTS ----------
if st.session_state.pending_tts:
    try:
        mp3_fp = io.BytesIO()
        gTTS(text=st.session_state.pending_tts.replace("*", ""), lang="en").write_to_fp(mp3_fp)
        st.session_state.audio_queue = mp3_fp.getvalue()
    except Exception:
        st.session_state.audio_queue = None
    finally:
        st.session_state.pending_tts = None
        st.rerun()
