/* REST and SSE client helpers for the Local Autonomous Agent ChatGPT UI */

async function jsonFetch(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

export const api = {
  getHealth: () => jsonFetch("/api/health"),
  getSettings: () => jsonFetch("/api/settings"),
  updateSettings: (patch) => jsonFetch("/api/settings", { method: "PATCH", body: JSON.stringify(patch) }),

  getModels: () => jsonFetch("/api/models"),
  startOllama: () => jsonFetch("/api/providers/ollama/start", { method: "POST" }),
  selectModel: (model, provider, warmup = false) =>
    jsonFetch("/api/models/load", {
      method: "POST",
      body: JSON.stringify({ model, provider, warmup }),
    }),

  getConnectors: () => jsonFetch("/api/connectors"),
  updateConnector: (id, patch) =>
    jsonFetch(`/api/connectors/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  getChats: (query = "") =>
    jsonFetch(`/api/chats${query ? `?q=${encodeURIComponent(query)}` : ""}`),
  createChat: (payload = {}) =>
    jsonFetch("/api/chats", { method: "POST", body: JSON.stringify(payload) }),
  getChat: (id) => jsonFetch(`/api/chats/${encodeURIComponent(id)}`),
  updateChat: (id, patch) =>
    jsonFetch(`/api/chats/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deleteChat: (id) =>
    jsonFetch(`/api/chats/${encodeURIComponent(id)}`, { method: "DELETE" }),

  getFiles: () => jsonFetch("/api/files"),
  deleteFile: (id) => jsonFetch(`/api/files/${encodeURIComponent(id)}`, { method: "DELETE" }),
  async uploadFile(file) {
    const form = new FormData();
    form.append("file", file, file.name);
    const res = await fetch("/api/files/upload", { method: "POST", body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Upload failed (${res.status})`);
    return data;
  },

  getSkills: () => jsonFetch("/api/skills"),
  createSkill: (payload) => jsonFetch("/api/skills", { method: "POST", body: JSON.stringify(payload) }),

  getRuns: (chatId = "") =>
    jsonFetch(`/api/runs${chatId ? `?chat_id=${encodeURIComponent(chatId)}` : ""}`),
  stopRun: (runId) => jsonFetch(`/api/runs/${encodeURIComponent(runId)}/stop`, { method: "POST" }),
  approveRun: (runId, approved) =>
    jsonFetch(`/api/runs/${encodeURIComponent(runId)}/approve`, {
      method: "POST",
      body: JSON.stringify({ approved }),
    }),

  getArtifacts: () => jsonFetch("/api/artifacts"),

  getXalgvStatus: () => jsonFetch("/api/xalgv/status"),
  startXalgv: () => jsonFetch("/api/xalgv/start", { method: "POST" }),
  getXalgvRuns: () => jsonFetch("/api/xalgv/runs"),
  getXalgvWorkspace: () => jsonFetch("/api/xalgv/workspace"),

  async streamChat(payload, onEvent, abortSignal) {
    const res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: abortSignal,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || `Stream failed (${res.status})`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const block of blocks) {
        if (!block.trim()) continue;
        let eventName = "message";
        const dataLines = [];
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLines.push(line.slice(5).trim());
          }
        }
        if (dataLines.length) {
          const rawJson = dataLines.join("\n");
          try {
            onEvent(eventName, JSON.parse(rawJson));
          } catch {
            onEvent(eventName, { raw: rawJson });
          }
        }
      }
    }
  },
};
