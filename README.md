# Askio – Tool-Enabled AI Chat Assistant

> **Your AI. Your Answers. Askio.**

Askio is a full-stack AI assistant that combines large language model reasoning with practical tools. Instead of relying only on a model's built-in knowledge, Askio can search the web, calculate expressions, execute Python snippets, read public webpages, retrieve current weather, and analyze uploaded documents.

Built with **React, Vite, Tailwind CSS, Python, Flask, and the Groq API**, Askio provides a responsive conversational interface with multi-conversation history, document uploads, source links, and helpful chat controls.

## 🚀 Live Demo

**Try Askio:** [https://askio-ai.onrender.com/](https://askio-ai.onrender.com/)

**Source code:** [https://github.com/antalaraj/askio](https://github.com/antalaraj/askio)

---

## ✨ Features

### AI chat and tool orchestration
- Groq-powered conversational assistant with configurable model selection through `GROQ_MODEL`.
- LLM function/tool calling with a controlled multi-step execution loop (up to five tool iterations).
- Tool selection for live information, calculations, Python execution, webpage reading, weather, and date/time.
- Conversation context preparation with message-length and history limits.
- Tool usage indicators and source links in assistant responses.

### Available tools

| Tool | What it does |
|---|---|
| Web search | Searches using Tavily when configured, with DuckDuckGo, Google News RSS, and Wikipedia fallbacks. |
| Calculator | Evaluates arithmetic, percentages, powers, trigonometry, logarithms, and selected statistical functions using a restricted Python AST evaluator. |
| Python execution | Runs submitted Python code in a time-limited subprocess with basic AST restrictions. |
| Webpage reader | Retrieves and extracts readable text from public HTTP/HTTPS webpages, with URL validation intended to reduce SSRF risks. |
| Weather | Retrieves current weather from Open-Meteo using a city or available browser coordinates, with IP-based location fallback. |
| Date and time | Provides local date/time context supplied by the browser and UTC timestamp information. |
| Document analysis | Extracts text from supported uploads and supplies it as context to the assistant. |

### Chat experience
- Create, switch, rename, and delete conversations.
- Automatically generate a conversation title from the first user message.
- Store conversation history in browser LocalStorage, with migration from the earlier single-chat storage format.
- Edit user messages and regenerate assistant responses.
- Stop an in-progress request, retry failed requests, and copy messages or code.
- Render Markdown, GitHub Flavored Markdown, code blocks, and mathematical notation.
- Display source links and tools used for assistant responses.
- Read assistant responses aloud using browser text-to-speech.
- Export conversations as Markdown.
- Dark and light themes, responsive layout, and drag-and-drop document upload.

### Document upload
Supported formats:
- PDF
- TXT
- Markdown (`.md`)
- CSV
- JSON

The backend accepts files up to **5 MB** and extracts up to **15,000 characters** of text for assistant context. The application also enforces a **6 MB** overall HTTP request limit.

> **Document handling note:** Askio currently uses extracted document text as prompt context. It does not implement a persistent vector database or embedding-based retrieval pipeline.

---

## 🧰 Technology Stack

| Layer | Technologies |
|---|---|
| Frontend | React 18, Vite 6, JavaScript |
| Styling | Tailwind CSS 4 |
| Icons | Lucide React |
| Markdown and math | React Markdown, remark-gfm, remark-math, KaTeX, rehype-katex |
| Backend | Python 3.11+, Flask 3 |
| AI integration | Groq Python SDK |
| Search | Tavily (optional), DuckDuckGo, Google News RSS, Wikipedia |
| HTTP and extraction | HTTPX, BeautifulSoup |
| PDF processing | pypdf |
| Weather | Open-Meteo |
| Production server | Gunicorn |
| Deployment configuration | Render Blueprint |

---

## 🏗️ Architecture

At a high level, requests follow this flow:

```text
User
  |
  v
React + Vite frontend
  |
  | HTTP / JSON
  v
Flask API
  |
  v
Groq LLM + tool-calling loop
  |
  +--> Web search
  +--> Calculator
  +--> Python subprocess
  +--> Public webpage reader
  +--> Weather / date-time
  +--> Uploaded document context
  |
  v
Assistant response + sources + tools used
  |
  v
React chat interface
```

### Repository structure

```text
askio/
├── frontend/
│   ├── public/
│   └── src/
│       ├── assets/
│       ├── components/
│       │   ├── ChatHeader.jsx
│       │   ├── ChatInput.jsx
│       │   ├── ChatMessage.jsx
│       │   ├── Sidebar.jsx
│       │   ├── TypingIndicator.jsx
│       │   ├── WelcomeScreen.jsx
│       │   └── ...
│       ├── hooks/
│       │   ├── useChat.js
│       │   ├── useConversations.js
│       │   └── useTheme.js
│       ├── services/
│       │   └── chatService.js
│       ├── utils/
│       │   ├── conversationUtils.js
│       │   ├── location.js
│       │   └── storage.js
│       ├── App.jsx
│       ├── main.jsx
│       └── index.css
│
├── backend/
│   ├── services/
│   │   ├── calculator_service.py
│   │   ├── code_executor_service.py
│   │   ├── document_service.py
│   │   ├── groq_service.py
│   │   ├── search_service.py
│   │   ├── url_service.py
│   │   └── weather_service.py
│   ├── tests/
│   │   └── test_api.py
│   ├── app.py
│   ├── requirements.txt
│   └── .env.example
│
├── render.yaml
└── README.md
```

---

## ⚙️ Environment Variables

### Backend — `backend/.env`

| Variable | Required | Description |
|---|---|---|
| `GROQ_API_KEY` | Yes | API key from [Groq Console](https://console.groq.com/). |
| `GROQ_MODEL` | No | Groq model identifier. Defaults to `qwen/qwen3.8-27b` in the current backend configuration. |
| `TAVILY_API_KEY` | No | Enables Tavily search; other search providers are used as fallbacks. |
| `WEATHER_API_KEY` | No | Optional example setting; current weather retrieval uses Open-Meteo without requiring this key. |
| `PORT` | No | Backend port; defaults to `5000`. |
| `FRONTEND_URL` | No | Frontend origin configuration for CORS. |

### Frontend — `frontend/.env`

| Variable | Required | Description |
|---|---|---|
| `VITE_API_URL` | Yes for local setup | Base URL of the Flask backend, e.g. `http://localhost:5000`. |

Use the supplied example files as starting points:

```bash
# From the repository root
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

Add your own Groq API key to `backend/.env`. **Never commit real API keys or secrets.**

---

## 💻 Run Locally

### Prerequisites
- Node.js 18 or newer and npm
- Python 3.11 or newer
- A Groq API key from [console.groq.com](https://console.groq.com)

### 1. Clone the repository

```bash
git clone https://github.com/antalaraj/askio.git
cd askio
```

### 2. Configure and start the backend

```bash
cd backend
python -m venv venv
```

Activate the environment:

**Windows PowerShell**
```powershell
.\venv\Scripts\Activate.ps1
```

**macOS / Linux**
```bash
source venv/bin/activate
```

Install dependencies and configure environment variables:

```bash
pip install -r requirements.txt
cp .env.example .env
```

Set your key and model in `backend/.env`:

```env
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=qwen/qwen3.8-27b
PORT=5000
FRONTEND_URL=http://localhost:5173,http://127.0.0.1:5173
```

Start Flask:

```bash
python app.py
```

The backend runs at `http://localhost:5000`. Check its status at:

```text
http://localhost:5000/api/health
```

### 3. Configure and start the frontend

Open a second terminal from the repository root:

```bash
cd frontend
npm install
cp .env.example .env
```

Set `frontend/.env`:

```env
VITE_API_URL=http://localhost:5000
```

Start the Vite development server:

```bash
npm run dev
```

Open [http://localhost:5173](http://localhost:5173).

---

## 🔌 API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | Returns API health, configured model, Groq key status, and enabled tools. |
| `POST` | `/api/chat` | Accepts conversation messages and optional client/document context; returns an assistant response. |
| `POST` | `/api/upload` | Extracts text from a supported uploaded document. |

### Example chat request

```json
{
  "messages": [
    {
      "role": "user",
      "content": "Calculate 25% of 80000"
    }
  ],
  "client_info": {
    "timezone": "Asia/Kolkata"
  }
}
```

The chat response includes the assistant role and content, plus `sources` and `tools_used` when available.

---

## 🧪 Testing

### Backend tests

From the repository root:

```bash
cd backend
python -m unittest tests/test_api.py
```

The existing test suite covers API health and validation, message sanitization and history limits, missing-key handling, mocked Groq responses, calculator behavior, basic Python execution restrictions, URL protection, and text upload.

### Frontend production build

```bash
cd frontend
npm install
npm run build
```

---

## ☁️ Deployment (Render)

The repository includes a `render.yaml` Blueprint describing two services:

- **Backend:** Python web service running Flask through Gunicorn.
- **Frontend:** Static site built with Vite and served from `frontend/dist`.

To deploy:
1. Push the repository to GitHub.
2. Open the [Render Dashboard](https://dashboard.render.com/).
3. Create a new Blueprint and select this repository.
4. Set `GROQ_API_KEY` in the backend service environment.
5. Review the frontend API URL and backend CORS origin settings for your deployed service URLs.
6. Deploy both services and verify the backend `/api/health` endpoint.

The live application link is **[https://askio-ai.onrender.com/](https://askio-ai.onrender.com/)**.

---

## 🔐 Security Notes

- Keep `GROQ_API_KEY` on the backend; do not expose it through frontend environment variables.
- Do not commit `.env` files, credentials, or private user data.
- The backend applies request-size limits, input checks, basic per-IP in-memory rate limiting, and response security headers.
- The webpage reader validates URLs to help block access to private and internal addresses.
- The Python execution service uses AST restrictions and a time-limited subprocess. These controls are **not equivalent to a hardened operating-system or container sandbox**.
- Before exposing the service to broader public usage, review CORS and trusted-origin handling, enforce trusted system prompts server-side, and isolate arbitrary code execution in a dedicated sandbox. Add authentication and centralized rate limiting for multi-user production deployments.

---

## 📌 Current Scope and Limitations

- Conversation history is stored in browser LocalStorage; there is no account-based cloud synchronization in the current implementation.
- Document analysis uses extracted text in the model context; persistent embeddings, vector search, and a full RAG pipeline are not currently implemented.
- The assistant uses one primary LLM orchestration flow with tool calling; the repository does not implement a coordinated multi-agent framework.
- Tool availability and model support depend on the configured Groq account and external services.
- Live weather and search results depend on the availability of their respective providers.

---

## 📄 License

No license file was verified as part of this README update. Please check the repository's current license before reusing or redistributing the project.

---

<p align="center">
  Built with ❤️ by <a href="https://github.com/antalaraj">Raj Antala</a>
  <br />
  <a href="https://askio-ai.onrender.com/">Live Demo</a> · <a href="https://github.com/antalaraj/askio">GitHub Repository</a>
</p>
