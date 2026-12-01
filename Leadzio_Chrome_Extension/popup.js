const API_BASE = "https://leadzio.vercel.app";

document.addEventListener("DOMContentLoaded", async () => {
  const clientEmailInput = document.getElementById("clientEmailInput");
  const apiInput = document.getElementById("apiKeyInput");
  const nameInput = document.getElementById("bizName");
  const emailInput = document.getElementById("bizEmail");
  const phoneInput = document.getElementById("bizPhone");
  const statusEl = document.getElementById("statusMsg");

  chrome.storage.local.get(["leadzio_api_key", "leadzio_client_email"], (res) => {
    if (res.leadzio_api_key) apiInput.value = res.leadzio_api_key;
    if (res.leadzio_client_email && clientEmailInput) clientEmailInput.value = res.leadzio_client_email;
  });

  apiInput.addEventListener("change", () => {
    chrome.storage.local.set({ leadzio_api_key: apiInput.value.trim() });
  });
  if (clientEmailInput) {
    clientEmailInput.addEventListener("change", () => {
      chrome.storage.local.set({ leadzio_client_email: clientEmailInput.value.trim() });
    });
  }

  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab && tab.id) {
      const results = await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        func: () => {
          const text = document.body ? document.body.innerText : "";
          const title = (document.title || "").split(/[-|•]/)[0].trim();
          const domain = location.hostname.replace(/^www\./, "");
          const mailto = Array.from(document.querySelectorAll('a[href^="mailto:"]'))
            .map(a => a.getAttribute("href").replace(/^mailto:/i, "").split("?")[0].trim());
          const rxEmails = text.match(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g) || [];
          const email = mailto[0] || rxEmails.find(e => !e.endsWith(".png") && !e.endsWith(".jpg")) || "";
          const tel = Array.from(document.querySelectorAll('a[href^="tel:"]'))
            .map(a => a.getAttribute("href").replace(/^tel:/i, "").trim())[0] || "";
          const rxPhone = (text.match(/(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}|(?:\+?880|0)1[3-9]\d{8}/) || [""])[0];
          return { title, domain, email, phone: tel || rxPhone };
        }
      });
      if (results && results[0] && results[0].result) {
        const d = results[0].result;
        nameInput.value = d.title || d.domain;
        emailInput.value = d.email || "";
        phoneInput.value = d.phone || "";
        nameInput.dataset.domain = d.domain || "";
      }
    }
  } catch (err) {
    statusEl.textContent = "Open any business website to auto-extract.";
  }

  document.getElementById("btnSaveLead").addEventListener("click", async () => {
    const key = apiInput.value.trim();
    const clientEmail = clientEmailInput ? clientEmailInput.value.trim() : "";
    if (!key && !clientEmail) {
      statusEl.style.color = "#FB7185";
      statusEl.textContent = "Enter your Account Email or Leadzio API Key first.";
      return;
    }
    chrome.storage.local.set({ leadzio_api_key: key, leadzio_client_email: clientEmail });
    statusEl.style.color = "#38BDF8";
    statusEl.textContent = "Saving lead...";
    try {
      const headers = { "Content-Type": "application/json" };
      if (key) headers["X-API-Key"] = key;
      if (clientEmail) headers["X-Client-Email"] = clientEmail;
      const resp = await fetch(`${API_BASE}/api/extension/save-lead`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          name: nameInput.value.trim(),
          domain: nameInput.dataset.domain || "",
          email: emailInput.value.trim(),
          phone: phoneInput.value.trim(),
          client_email: clientEmail,
          location: "Chrome Extension"
        })
      });
      const data = await resp.json();
      statusEl.style.color = data.success ? "#34D399" : "#FB7185";
      statusEl.textContent = data.message || (data.success ? "Saved!" : "Failed");
    } catch (e) {
      statusEl.style.color = "#FB7185";
      statusEl.textContent = "Network error: " + e.message;
    }
  });
});
