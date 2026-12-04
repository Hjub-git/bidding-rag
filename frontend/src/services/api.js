import axios from 'axios';

// 创建 axios 实例
const api = axios.create({
  // 走 dev server 代理（vue.config.js 把 /api 转发到 8080 后端）
  baseURL: '/api',
  timeout: 10000
});

// 请求拦截器
api.interceptors.request.use(
  config => {
    const token = localStorage.getItem('token');
    if (token) {
      config.headers['Authorization'] = `Bearer ${token}`;
    }
    return config;
  },
  error => {
    return Promise.reject(error);
  }
);

// 响应拦截器：后端统一返回 { code, message, data }，这里直接解包 data
api.interceptors.response.use(
  response => {
    const body = response.data;
    if (body && typeof body === 'object' && Object.prototype.hasOwnProperty.call(body, 'data')) {
      return body.data;
    }
    return body;
  },
  error => {
    const status = error.response && error.response.status;
    const url = error.config && error.config.url;
    const skipRedirect = error.config && error.config.skipAuthRedirect;
    if (status === 401 && !skipRedirect && url && url.indexOf('/auth/login') === -1) {
      localStorage.removeItem('token');
      localStorage.removeItem('user');
      if (window.location.pathname !== '/login') {
        window.location.href = '/login';
      }
    }
    return Promise.reject(error);
  }
);

// 用户相关 API（封闭平台仅保留登录）
export const userApi = {
  login(data) {
    return api.post('/auth/login', data);
  }
};

// 认证相关 API
export const authApi = {
  logout(token) {
    const config = { skipAuthRedirect: true };
    if (token) {
      config.headers = { Authorization: `Bearer ${token}` };
    }
    return api.post('/auth/logout', null, config);
  }
};

// 招标标段相关 API
export const tenderApi = {
  getTenders(params) {
    return api.get('/tenders', { params });
  },
  getMyTenders(params) {
    return api.get('/my-tenders', { params });
  },
  getTenderDetail(id) {
    return api.get(`/tenders/${id}`);
  },
  createTender(data) {
    return api.post('/tenders', data);
  },
  updateTender(id, data) {
    return api.put(`/tenders/${id}`, data);
  }
};

// 投标档案与合规审查 API
export const bidApi = {
  getBids(params) {
    return api.get('/bids', { params });
  },
  createBid(data) {
    return api.post('/bids', data);
  },
  uploadBidDocument(bidId, file) {
    const formData = new FormData();
    formData.append('file', file);
    return api.post(`/bids/${bidId}/document`, formData, { timeout: 120000 });
  },
  uploadQuotation(bidId, file) {
    const formData = new FormData();
    formData.append('file', file);
    return api.post(`/bids/${bidId}/quotation`, formData, { timeout: 120000 });
  },
  getManufacturers() {
    return api.get('/bids/manufacturers');
  },
  checkCompliance(bidId, data) {
    return api.post(`/bids/${bidId}/compliance-check`, data || {}, { timeout: 180000 });
  },
  getComplianceReport(bidId) {
    return api.get(`/bids/${bidId}/compliance-report`);
  },
  getTenderComplianceSummary(tenderId) {
    return api.get(`/tenders/${tenderId}/bids-compliance-summary`);
  }
};

// 合规条款人工复核裁决与审计留痕 API
export const bidComplianceApi = {
  decideItem(bidId, payload) {
    return api.patch(`/bids/${bidId}/compliance-items/decision`, payload);
  },
  getAudits(bidId) {
    return api.get(`/bids/${bidId}/compliance-audits`);
  }
};

// 批量初审与死信重试 API（Redis Stream 扇出 → 串标汇合）
export const batchReviewApi = {
  startBatchReview(tenderId) {
    return api.post(`/tenders/${tenderId}/batch-review`, null, { timeout: 120000 });
  },
  getLatestBatchReview(tenderId) {
    return api.get(`/tenders/${tenderId}/batch-review/latest`);
  },
  getBatchReview(jobId) {
    return api.get(`/batch-reviews/${jobId}`);
  },
  retryBatchItem(jobId, itemId) {
    return api.post(`/batch-reviews/${jobId}/items/${itemId}/retry`);
  }
};

// AI 治理状态监控 API（限流 / 熔断器 / 语义缓存）
export const governanceApi = {
  getStatus(tenderId) {
    return api.get('/governance/status', {
      params: tenderId ? { tender_id: tenderId } : undefined
    });
  }
};

// 招标文件 RAG 相关 API
export const ragApi = {
  upload(tenderId, file, asyncMode = false) {
    const formData = new FormData();
    formData.append('tender_id', tenderId);
    formData.append('file', file);
    if (asyncMode) {
      formData.append('async', 'true');
    }
    return api.post('/rag/upload', formData, { timeout: 300000 });
  },
  listDocuments(tenderId) {
    return api.get(`/tenders/${tenderId}/documents`);
  },
  deleteDocument(tenderId, docId) {
    return api.delete(`/tenders/${tenderId}/documents/${docId}`);
  },
  async fetchDocumentBlob(tenderId, docId) {
    const token = localStorage.getItem('token');
    const resp = await fetch(`/api/tenders/${tenderId}/documents/${docId}/file`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {}
    });
    if (!resp.ok) {
      throw new Error(`加载原文失败 (${resp.status})`);
    }
    return resp.blob();
  },
  getAnalysis(tenderId) {
    return api.get('/rag/analysis', { params: { tender_id: tenderId } });
  },
  analyze(tenderId, force = false) {
    return api.post('/rag/analyze', { tender_id: tenderId, force }, { timeout: 180000 });
  },
  complianceCheck(tenderId, bidContent) {
    return api.post('/rag/compliance-check', { tender_id: tenderId, bid_content: bidContent }, { timeout: 180000 });
  }
};

/**
 * 公共带 JWT 鉴权的 Blob 文件下载工具（统一处理 Word 等导出接口）。
 */
export async function downloadAuthBlob(url, options = {}) {
  const {
    fileName = '',
    fallbackName = 'download.docx',
    errorPrefix = '导出文件失败',
    requiredExt = '.docx'
  } = options;

  const token = localStorage.getItem('token');
  const resp = await fetch(url, {
    method: 'GET',
    headers: token ? { Authorization: `Bearer ${token}` } : {}
  });
  if (!resp.ok) {
    let msg = `${errorPrefix} (${resp.status})`;
    try {
      const text = await resp.text();
      if (text) {
        const parsed = JSON.parse(text);
        if (parsed && parsed.message) {
          msg = parsed.message;
        }
      }
    } catch (e) {
      // 忽略非 JSON 错误体
    }
    throw new Error(msg);
  }

  const blob = await resp.blob();
  let finalName = (fileName || '').trim();
  if (!finalName) {
    const disposition = resp.headers.get('content-disposition') || '';
    const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
    const plainMatch = /filename="?([^";]+)"?/i.exec(disposition);
    if (utf8Match && utf8Match[1]) {
      try {
        finalName = decodeURIComponent(utf8Match[1]);
      } catch (e) {
        finalName = utf8Match[1];
      }
    } else if (plainMatch && plainMatch[1]) {
      finalName = plainMatch[1];
    } else {
      finalName = fallbackName;
    }
  }
  if (requiredExt && !finalName.toLowerCase().endsWith(requiredExt.toLowerCase())) {
    finalName += requiredExt;
  }

  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = objectUrl;
  link.download = finalName;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => {
    try {
      URL.revokeObjectURL(objectUrl);
    } catch (e) {
      // 忽略释放异常
    }
  }, 1000);
  return true;
}

// 招标文件起草辅助（标前工具）相关 API
export const docGenApi = {
  getTemplates() {
    return api.get('/tenders/docgen/templates');
  },
  listDrafts(tenderId) {
    return api.get(`/tenders/${tenderId}/drafts`);
  },
  generateDraft(tenderId, payload) {
    return api.post(`/tenders/${tenderId}/drafts/generate`, payload, { timeout: 180000 });
  },
  updateDraft(tenderId, draftId, payload) {
    return api.put(`/tenders/${tenderId}/drafts/${draftId}`, payload, { timeout: 180000 });
  },
  auditDraft(tenderId, draftId, payload) {
    return api.post(`/tenders/${tenderId}/drafts/${draftId}/audit`, payload || {}, { timeout: 120000 });
  },
  publishToRag(tenderId, draftId) {
    return api.post(`/tenders/${tenderId}/drafts/${draftId}/publish-to-rag`, null, { timeout: 300000 });
  },
  downloadDocx(tenderId, draftId, fileName) {
    return downloadAuthBlob(`/api/tenders/${tenderId}/drafts/${draftId}/export`, {
      fileName,
      fallbackName: `招标文件_${tenderId}_v${draftId}.docx`,
      errorPrefix: '导出 Word 失败',
      requiredExt: '.docx'
    });
  }
};

// 专家评标打分与综合评审报告相关 API
export const evaluationApi = {
  calculate(tenderId, scoringRules = {}, isAsync = false) {
    return api.post(`/tenders/${tenderId}/evaluation/calculate?async=${isAsync}`, scoringRules, { timeout: 120000 });
  },
  getReport(tenderId) {
    return api.get(`/tenders/${tenderId}/evaluation/report`);
  },
  getTaskProgress(taskId) {
    return api.get(`/tasks/${taskId}/progress`);
  },
  downloadDocx(tenderId, fileName) {
    return downloadAuthBlob(`/api/tenders/${tenderId}/evaluation/export-docx`, {
      fileName,
      fallbackName: `评标委员会综合评审报告_标段${tenderId}.docx`,
      errorPrefix: '导出评标报告 Word 失败',
      requiredExt: '.docx'
    });
  }
};

// 围标串标与雷同性智能排查相关 API
export const collusionApi = {
  analyzeCollusion(tenderId, data = {}, async = false) {
    return api.post(`/tenders/${tenderId}/collusion/analyze?async=${async}`, data, { timeout: 120000 });
  },
  getCollusionReport(tenderId) {
    return api.get(`/tenders/${tenderId}/collusion/report`);
  }
};

// 多专家独立评标室与打分汇总相关 API
export const expertEvaluationApi = {
  submitScores(tenderId, data) {
    return api.post(`/tenders/${tenderId}/experts/scores`, data);
  },
  getMyScores(tenderId) {
    return api.get(`/tenders/${tenderId}/experts/scores/my`);
  },
  getScoreSummary(tenderId) {
    return api.get(`/tenders/${tenderId}/experts/scores/summary`);
  }
};

export default api;
