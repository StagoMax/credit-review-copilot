(function () {
  "use strict";

  const domain = document.body.dataset.domain;
  const caseEndpoint = document.body.dataset.caseEndpoint;
  const elements = Object.fromEntries(
    [
      "caseCount", "caseJson", "caseLoadStatus", "caseSelect", "caseSummary",
      "configurationAlert", "dispatchForm", "formError", "idempotencyKey",
      "matchCount", "newKey", "operationSummary", "overallStatus",
      "refreshStatus", "requestPreview", "resultBody", "resultStatus",
      "sendButton", "triggerSummary",
    ].map((id) => [id, document.getElementById(id)]),
  );

  const state = { selectedCase: null, provider: null, sending: false, previewSequence: 0 };

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  function setPill(element, text, tone = "neutral") {
    element.textContent = text;
    element.className = `status-pill status-${tone}`;
  }

  function setAlert(text, tone = "info") {
    elements.configurationAlert.textContent = text;
    elements.configurationAlert.className = `alert alert-${tone}`;
  }

  function setFormError(message = "") {
    elements.formError.hidden = !message;
    elements.formError.textContent = message;
  }

  function errorMessage(error) {
    return error instanceof Error ? error.message : String(error);
  }

  async function requestJson(url, options = {}) {
    const response = await fetch(url, options);
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || payload.error || `HTTP ${response.status}`);
    return payload;
  }

  function postJson(url, body) {
    return requestJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  function generateIdempotencyKey() {
    const prefix = domain === "work_injury" ? "work-injury" : "credit-review";
    const caseId = elements.caseSelect.value || "case";
    const suffix = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;
    elements.idempotencyKey.value = `${prefix}:${caseId}:${suffix}`;
  }

  function updateSendState() {
    elements.sendButton.disabled = !(
      state.selectedCase &&
      state.provider?.providerConnected &&
      elements.idempotencyKey.value.trim() &&
      !state.sending
    );
  }

  function caseOptionLabel(item) {
    if (domain === "work_injury") {
      const amount = Number(item.expense_total || 0).toLocaleString("zh-CN", { style: "currency", currency: "CNY" });
      return `${item.case_id} · ${item.worker_name || "未知工伤人"} · ${amount}`;
    }
    const amount = Number(item.loan_amount || 0).toLocaleString("zh-CN", { style: "currency", currency: "CNY", maximumFractionDigits: 0 });
    return `${item.case_id} · ${item.applicant_name || "未知申请人"} · ${amount}`;
  }

  function renderCaseSummary(caseData) {
    let facts;
    if (domain === "work_injury") {
      const expenseTotal = (caseData.expense_lines || []).reduce((sum, item) => sum + Number(item.amount || 0), 0);
      facts = [
        ["案件编号", caseData.case_id], ["参保地", caseData.region || "—"],
        ["工伤人", caseData.worker_name || "—"], ["用人单位", caseData.employer_name || "—"],
        ["医疗费用", expenseTotal.toLocaleString("zh-CN", { style: "currency", currency: "CNY" })],
        ["材料 / 费用明细", `${(caseData.materials || []).length} / ${(caseData.expense_lines || []).length}`],
      ];
    } else {
      const documents = (caseData.documents || []).filter((item) => item && typeof item === "object");
      const fields = (documents.find((item) => item.document_type === "loan_application") || {}).fields || {};
      facts = [
        ["案件编号", caseData.case_id], ["申请人", fields.applicant_name || fields.company_name || "—"],
        ["贷款金额", Number(fields.loan_amount || 0).toLocaleString("zh-CN", { style: "currency", currency: "CNY", maximumFractionDigits: 0 })],
        ["贷款期限", fields.loan_term_months ? `${fields.loan_term_months} 个月` : "—"],
        ["贷款用途", fields.loan_purpose || "—"], ["材料数量", `${documents.length} 份`],
      ];
    }
    elements.caseSummary.classList.remove("skeleton");
    elements.caseSummary.innerHTML = facts.map(([label, value]) =>
      `<div class="fact"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`,
    ).join("");
    elements.caseJson.textContent = JSON.stringify(caseData, null, 2);
  }

  function dispatchInput() {
    return { caseId: elements.caseSelect.value, idempotencyKey: elements.idempotencyKey.value.trim() };
  }

  async function refreshPreview() {
    const input = dispatchInput();
    if (!state.selectedCase || !input.idempotencyKey) {
      elements.requestPreview.textContent = "等待案件与幂等键…";
      updateSendState();
      return;
    }
    const sequence = ++state.previewSequence;
    try {
      const preview = await postJson("/api/opentopia-flow/preview", input);
      if (sequence === state.previewSequence) elements.requestPreview.textContent = JSON.stringify(preview, null, 2);
    } catch (error) {
      if (sequence === state.previewSequence) elements.requestPreview.textContent = `无法生成预览：${errorMessage(error)}`;
    }
    updateSendState();
  }

  async function loadSelectedCase({ refreshKey = true } = {}) {
    const caseId = elements.caseSelect.value;
    if (!caseId) return;
    elements.caseSelect.disabled = true;
    elements.caseSummary.className = "case-summary skeleton";
    elements.caseSummary.textContent = "正在读取案件摘要…";
    try {
      state.selectedCase = await requestJson(`${caseEndpoint}/${encodeURIComponent(caseId)}`);
      renderCaseSummary(state.selectedCase);
      setPill(elements.caseLoadStatus, "已导入", "success");
      if (refreshKey) generateIdempotencyKey();
      await refreshPreview();
    } catch (error) {
      state.selectedCase = null;
      elements.caseSummary.classList.remove("skeleton");
      elements.caseSummary.textContent = errorMessage(error);
      setPill(elements.caseLoadStatus, "载入失败", "danger");
    } finally {
      elements.caseSelect.disabled = false;
      updateSendState();
    }
  }

  async function loadCases() {
    try {
      const payload = await requestJson(caseEndpoint);
      const cases = Array.isArray(payload) ? payload : [];
      elements.caseSelect.innerHTML = cases.map((item) =>
        `<option value="${escapeHtml(item.case_id)}">${escapeHtml(caseOptionLabel(item))}</option>`,
      ).join("");
      elements.caseCount.textContent = `已载入 ${cases.length} 个案件`;
      elements.caseSelect.disabled = cases.length === 0;
      if (!cases.length) throw new Error("项目案件目录中没有可用案件。");
      await loadSelectedCase();
    } catch (error) {
      setPill(elements.caseLoadStatus, "载入失败", "danger");
      elements.caseCount.textContent = "案件载入失败";
      elements.caseSummary.classList.remove("skeleton");
      elements.caseSummary.textContent = errorMessage(error);
    }
  }

  function renderProviderStatus(provider) {
    elements.triggerSummary.textContent = provider.triggerEventId || "case.submitted";
    elements.operationSummary.textContent = "由 Flow 内的 Agent 使用授权工具";
    if (provider.providerConnected) {
      setPill(elements.overallStatus, "链路已授权", "success");
      setPill(elements.matchCount, "Webhook 已订阅", "success");
      setAlert("Connection 已通过 OAuth 注册签名事件回调。这里只显示业务事件预览；只有点击“手动发送”才会触发 Flow。", "success");
    } else {
      setPill(elements.overallStatus, "等待授权", "warning");
      setPill(elements.matchCount, "等待订阅", "warning");
      setAlert(provider.error || "请先在 OpenTopia 中为该远程 MCP Connection 点击“连接账号”。", "warning");
    }
    updateSendState();
  }

  async function loadProviderStatus() {
    elements.refreshStatus.disabled = true;
    setPill(elements.overallStatus, "正在检查", "neutral");
    try {
      state.provider = await requestJson("/api/opentopia-flow/status");
      renderProviderStatus(state.provider);
    } catch (error) {
      state.provider = null;
      setPill(elements.overallStatus, "检查失败", "danger");
      setPill(elements.matchCount, "状态不可用", "danger");
      setAlert(errorMessage(error), "danger");
    } finally {
      elements.refreshStatus.disabled = false;
      updateSendState();
    }
  }

  function setSending(sending) {
    state.sending = sending;
    elements.sendButton.querySelector(".button-label").hidden = sending;
    elements.sendButton.querySelector(".button-loading").hidden = !sending;
    updateSendState();
  }

  function renderReceipt(response) {
    const results = Array.isArray(response.results) ? response.results : [];
    setPill(elements.resultStatus, results.length ? "OpenTopia 已接收" : "未匹配 Flow", results.length ? "success" : "warning");
    elements.resultBody.className = results.length ? "result-grid" : "result-empty";
    if (!results.length) {
      elements.resultBody.innerHTML = "<strong>签名事件已送达，但没有匹配到运行中的 Flow</strong><span>回到 OpenTopia 检查 Trigger 所选 Connection 与 case.submitted 事件。</span>";
      return;
    }
    elements.resultBody.innerHTML = results.map((result) => {
      const flowCase = result.case || {};
      const run = result.run || {};
      return `<article class="result-item">
        <div class="result-item__header"><strong>${escapeHtml(flowCase.flowId || run.flowId || "Flow")}</strong><span class="status-pill status-success">已受理</span></div>
        <div class="result-meta"><span>Case <code>${escapeHtml(flowCase.id || "—")}</code></span><span>Run <code>${escapeHtml(run.id || "等待创建")}</code></span><span>${result.reused ? "复用已有幂等结果" : "新建调度"}</span></div>
        <div class="alert alert-info">后续节点状态、人工审批和最终输出由 OpenTopia 保存，请在 OpenTopia 的“运行记录”中查看。</div>
      </article>`;
    }).join("");
  }

  async function dispatch(event) {
    event.preventDefault();
    setFormError();
    setSending(true);
    try {
      const response = await postJson("/api/opentopia-flow/dispatch", dispatchInput());
      renderReceipt(response);
    } catch (error) {
      setFormError(errorMessage(error));
      setPill(elements.resultStatus, "发送失败", "danger");
    } finally {
      setSending(false);
    }
  }

  elements.caseSelect.addEventListener("change", () => void loadSelectedCase());
  elements.idempotencyKey.addEventListener("input", () => void refreshPreview());
  elements.newKey.addEventListener("click", () => { generateIdempotencyKey(); void refreshPreview(); });
  elements.refreshStatus.addEventListener("click", () => void loadProviderStatus());
  elements.dispatchForm.addEventListener("submit", dispatch);

  generateIdempotencyKey();
  void Promise.all([loadCases(), loadProviderStatus()]);
})();
