document.addEventListener("DOMContentLoaded", () => {
  const root = document.documentElement;
  const themeToggle = document.querySelector("[data-theme-toggle]");
  const themeLabel = document.querySelector("[data-theme-label]");
  const themeIcon = document.querySelector("[data-theme-icon]");

  const getTheme = () => root.dataset.theme === "dark" ? "dark" : "light";
  const updateThemeControl = (theme) => {
    if (!themeToggle) return;
    const dark = theme === "dark";
    themeToggle.setAttribute("aria-pressed", String(dark));
    themeToggle.setAttribute("aria-label", dark ? "Aktifkan light mode" : "Aktifkan dark mode");
    if (themeLabel) themeLabel.textContent = dark ? "Light mode" : "Dark mode";
    if (themeIcon) themeIcon.textContent = dark ? "☀" : "☾";
  };

  updateThemeControl(getTheme());
  if (themeToggle) themeToggle.addEventListener("click", () => {
    const next = getTheme() === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    try { localStorage.setItem("inventory-theme", next); } catch (_) {}
    updateThemeControl(next);
  });

  const profileToggle = document.querySelector("[data-profile-toggle]");
  const profileMenu = document.querySelector("[data-profile-menu]");
  if (profileToggle && profileMenu) {
    profileToggle.addEventListener("click", () => { profileMenu.hidden = !profileMenu.hidden; });
    document.addEventListener("click", (event) => { if (!profileMenu.contains(event.target) && !profileToggle.contains(event.target)) profileMenu.hidden = true; });
  }

  const assistantPanel = document.querySelector("[data-assistant-panel]");
  const assistantOpen = document.querySelector("[data-assistant-open]");
  const assistantClose = document.querySelector("[data-assistant-close]");
  const assistantForm = document.querySelector("[data-assistant-form]");
  const assistantInput = document.querySelector("[data-assistant-input]");
  const assistantMessages = document.querySelector("[data-assistant-messages]");
  const assistantHistory = [];
  const addAssistantMessage = (text, role) => {
    const item = document.createElement("div");
    item.className = `assistant-message assistant-message-${role}`;
    item.textContent = text;
    assistantMessages.appendChild(item);
    assistantMessages.scrollTop = assistantMessages.scrollHeight;
  };
  const askAssistant = async (message) => {
    if (!message || !assistantMessages) return;
    addAssistantMessage(message, "user");
    assistantHistory.push({role: "user", content: message});
    const loading = document.createElement("div");
    loading.className = "assistant-message assistant-message-bot";
    loading.textContent = "Sedang mencari data inventory...";
    assistantMessages.appendChild(loading);
    try {
      const response = await fetch("/api/assistant/chat", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({message, history: assistantHistory.slice(-8)})});
      const data = await response.json();
      loading.remove();
      const answer = data.answer || data.error || "Assistant tidak dapat menjawab saat ini.";
      addAssistantMessage(answer, "bot");
      assistantHistory.push({role: "assistant", content: answer});
    } catch (_) { loading.textContent = "Koneksi assistant gagal. Silakan coba lagi."; }
  };
  if (assistantOpen && assistantPanel) assistantOpen.addEventListener("click", () => { assistantPanel.hidden = false; assistantInput?.focus(); });
  if (assistantClose && assistantPanel) assistantClose.addEventListener("click", () => { assistantPanel.hidden = true; });
  document.querySelectorAll("[data-assistant-prompt]").forEach((button) => button.addEventListener("click", () => askAssistant(button.dataset.assistantPrompt)));
  if (assistantForm) assistantForm.addEventListener("submit", (event) => { event.preventDefault(); const value = assistantInput.value.trim(); assistantInput.value = ""; askAssistant(value); });

  const sidebar = document.querySelector(".sidebar");
  const toggle = document.querySelector("[data-sidebar-toggle]");
  if (toggle && sidebar) toggle.addEventListener("click", () => sidebar.classList.toggle("open"));

  document.querySelectorAll("form[data-loading]").forEach((form) => {
    form.addEventListener("submit", () => {
      const button = form.querySelector("button[type=submit]");
      if (button) {
        button.disabled = true;
        button.dataset.originalText = button.innerHTML;
        button.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Memproses...';
      }
    });
  });
});
