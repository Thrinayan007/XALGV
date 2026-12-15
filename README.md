# ChatGPT Clone Interface — Local Autonomous Computer-Using Agent

A ChatGPT-faithful web interface built for the **Local Autonomous Computer-Using Agent** architecture (`Python` + `SQLite` + zero-dependency frontend).

## Features
- **Exact ChatGPT App Experience**: Collapsible left sidebar with chronological history (`Pinned`, `Today`, `Yesterday`, `Previous 7 Days`, `Older`), `Ctrl+K` search, centered empty state, bottom-docked rounded composer, Dark (`#212121`) & Light (`#ffffff`) themes, Temporary Chat mode, code blocks with copy button, and collapsible `<think>` reasoning accordions.
- **Local LLM Model Selector Dropdown** (Top-left header & composer pill):
  - Auto-discovers installed and running local models from **Ollama** (`127.0.0.1:11434`), **llama.cpp** (`127.0.0.1:8080`), **LM Studio** (`127.0.0.1:1234`), **vLLM** (`127.0.0.1:8000`), and local `.gguf` model folders.
  - Displays VRAM residency (`Loaded`), quantization (`Q4_K_M`), parameter size, 8 GB VRAM budget fit, capabilities (`Tools`, `Vision`, `Thinking`), and project role tags (`Orchestrator`, `Router / Fast`, `Vision-Language`).
  - Supports **Preview Mode** if you want to test the UI & connectors before starting a local LLM runtime.
- **Connectors Dropdown (`+` button & `Connectors` pill)**:
  - **Add photos & files**: Drag-and-drop or upload PDF, Markdown, CSV, code, and images.
  - **Web search**: Live search via local **SearXNG** or **DuckDuckGo** with clickable source citations.
  - **Files & Knowledge**: Keyword-grounded retrieval across uploaded files and `./sandbox_workspace/`.
  - **Sandbox terminal**: Executes commands in a configured Linux Sandbox FastAPI server or isolated `./sandbox_workspace/` with human-in-the-loop **Permission Approval Cards** (`read-only`, `workspace-write`, `network`, `destructive`).
  - **Browser automation**, **Vision & screen**, **Paper translation**, **Create document / canvas**, and **MCP connectors**.
- **Agent Control Loop Inspector & Kill Switch**: Side drawer displaying live `Observe -> Decide -> Permission -> Act -> Verify` steps, sources, artifacts, and an immediate **Kill Switch** stop button.

## Running Locally with XALGV Backend

1. Start the **XALGV** services and Web UI backend inside `XALGV/` (unchanged):
   ```powershell
   cd XALGV
   docker compose up -d
   .\.venv\Scripts\python -m local_agent.ui
   ```
   *(If `XALGV/.venv` is configured, you can also click **Start XALGV (:7860)** from the **XALGV** tab inside the UI.)*

2. Start this ChatGPT Clone frontend interface from the root directory:
   ```powershell
   python app.py --open
   ```

By default, the ChatGPT UI runs on `http://127.0.0.1:8765` and automatically connects to:
- **XALGV UI Backend**: `http://127.0.0.1:7860` (`/api/models`, `/api/run`, `/api/artifact`)
- **XALGV Sandbox Tool Server**: `http://127.0.0.1:9000` (`/health`, `/tools/shell`)
- **XALGV SearXNG Search**: `http://127.0.0.1:8080`
- **XALGV noVNC Browser Desktop**: `http://127.0.0.1:6080`
- **Ollama**: `http://127.0.0.1:11434`

If `XALGV` (`:7860`) is offline, **Auto** mode seamlessly falls back to direct local LLM streaming via Ollama/llama.cpp/LM Studio.
