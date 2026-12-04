<template>
  <div class="agent-trace-panel">
    <div v-if="deviationDesc" class="trace-verdict-summary">
      <span class="trace-verdict-label">审查结论说明：</span>
      <span class="trace-verdict-text">{{ deviationDesc }}</span>
    </div>

    <div v-if="normalizedSteps.length === 0" class="trace-empty">
      <i class="el-icon-info"></i>
      <span v-if="reviewMode === 'agent'">该条款由深度核查模式完成判定，暂无多步核查追溯明细。</span>
      <span v-else>该条款通过规则核查 / 单次检索直接判定，未触发多步深度核查。</span>
    </div>

    <div v-else class="trace-timeline-wrapper">
      <div class="trace-header">
        <span class="trace-header-title">
          <i class="el-icon-connection"></i> 核查证据追溯（共 {{ normalizedSteps.length }} 步）
        </span>
        <span v-if="totalLatencyMs !== null" class="trace-total-latency">
          累计耗时 {{ totalLatencyMs }} ms
        </span>
      </div>

      <el-timeline class="trace-timeline">
        <el-timeline-item
          v-for="(item, idx) in normalizedSteps"
          :key="'step-' + idx"
          :type="timelineItemType(item.toolRaw)"
          size="normal"
        >
          <div class="trace-step-card">
            <div class="trace-step-top">
              <span class="trace-step-index">第 {{ item.stepNo }} 步</span>
              <el-tag :type="toolTagType(item.toolRaw)" size="mini" effect="plain">
                {{ item.toolLabel }}
              </el-tag>
              <span v-if="item.latencyMs !== null" class="trace-latency">
                <i class="el-icon-time"></i> {{ item.latencyMs }} ms
              </span>
            </div>

            <div v-if="item.argsText" class="trace-step-row">
              <span class="trace-row-label">参数摘要：</span>
              <code class="trace-args-code">{{ item.argsText }}</code>
            </div>

            <div v-if="item.summaryText" class="trace-step-row">
              <span class="trace-row-label">返回摘要：</span>
              <span class="trace-summary-text">{{ item.summaryText }}</span>
            </div>

            <div v-if="item.chunkIds.length > 0" class="trace-step-row trace-chunks-row">
              <span class="trace-row-label">关联片段：</span>
              <el-tag
                v-for="(cid, cIdx) in item.chunkIds"
                :key="'cid-' + cIdx"
                size="mini"
                type="info"
                class="trace-chunk-tag"
              >#{{ cid }}</el-tag>
            </div>
          </div>
        </el-timeline-item>
      </el-timeline>
    </div>
  </div>
</template>

<script>
const TOOL_LABEL_MAP = {
  search_bid_doc: '换说法二次检索',
  read_neighbors: '读取上下文邻块',
  compare_quantity: '单位换算核验',
  finalize: '提交裁决',
  search_tender_doc: '检索招标原文'
};

export default {
  name: 'AgentTraceTimeline',
  props: {
    trace: {
      type: [Array, String],
      default: () => []
    },
    reviewMode: {
      type: String,
      default: ''
    },
    deviationDesc: {
      type: String,
      default: ''
    }
  },
  computed: {
    parsedTrace() {
      if (!this.trace) return [];
      if (Array.isArray(this.trace)) return this.trace;
      if (typeof this.trace === 'string') {
        try {
          const parsed = JSON.parse(this.trace);
          return Array.isArray(parsed) ? parsed : [];
        } catch (e) {
          return [];
        }
      }
      return [];
    },
    normalizedSteps() {
      return this.parsedTrace
        .filter(item => item !== null && item !== undefined)
        .map((st, idx) => {
          if (typeof st !== 'object') {
            return {
              stepNo: idx + 1,
              toolRaw: 'step',
              toolLabel: '审查步骤',
              argsText: '',
              summaryText: String(st),
              chunkIds: [],
              latencyMs: null
            };
          }
          const toolRaw = String(st.tool || st.tool_name || st.name || '').trim();
          const toolLabel = TOOL_LABEL_MAP[toolRaw] || '核查步骤';
          const rawArgs = st.args !== undefined ? st.args : st.arguments;
          const rawChunks = Array.isArray(st.chunk_ids)
            ? st.chunk_ids
            : (Array.isArray(st.chunkIds) ? st.chunkIds : []);
          const rawLatency = st.latency_ms !== undefined ? st.latency_ms : st.latencyMs;
          const latencyNum = typeof rawLatency === 'number' && !Number.isNaN(rawLatency)
            ? rawLatency
            : null;
          return {
            stepNo: st.step !== undefined && st.step !== null ? st.step : idx + 1,
            toolRaw,
            toolLabel,
            argsText: this.formatArgs(rawArgs),
            summaryText: String(st.summary || st.result_summary || st.output || '').trim(),
            chunkIds: rawChunks,
            latencyMs: latencyNum
          };
        });
    },
    totalLatencyMs() {
      const values = this.normalizedSteps
        .map(s => s.latencyMs)
        .filter(v => v !== null);
      if (values.length === 0) return null;
      return values.reduce((acc, cur) => acc + cur, 0);
    }
  },
  methods: {
    formatArgs(args) {
      if (args === undefined || args === null || args === '') return '';
      if (typeof args === 'string') return args.trim();
      if (typeof args === 'object') {
        const keys = Object.keys(args);
        if (keys.length === 0) return '';
        try {
          return JSON.stringify(args);
        } catch (e) {
          return '';
        }
      }
      return String(args);
    },
    toolTagType(toolRaw) {
      if (toolRaw === 'finalize') return 'success';
      if (toolRaw === 'compare_quantity') return 'warning';
      if (toolRaw === 'read_neighbors') return 'info';
      return 'primary';
    },
    timelineItemType(toolRaw) {
      if (toolRaw === 'finalize') return 'success';
      if (toolRaw === 'compare_quantity') return 'warning';
      return 'primary';
    }
  }
};
</script>

<style scoped>
.agent-trace-panel {
  padding: 12px 18px;
  background: #f8fafc;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
}
.trace-verdict-summary {
  font-size: 12px;
  color: #334155;
  margin-bottom: 10px;
  padding-bottom: 8px;
  border-bottom: 1px dashed #cbd5e1;
  line-height: 1.5;
}
.trace-verdict-label {
  font-weight: 600;
  color: #475569;
}
.trace-empty {
  font-size: 12px;
  color: #64748b;
  display: flex;
  align-items: center;
  gap: 6px;
}
.trace-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.trace-header-title {
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
}
.trace-total-latency {
  font-size: 12px;
  color: #64748b;
}
.trace-timeline {
  padding-left: 4px;
}
.trace-step-card {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 8px 12px;
}
.trace-step-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
}
.trace-step-index {
  font-size: 12px;
  font-weight: 700;
  color: #1e293b;
}
.trace-tool-code {
  font-size: 11px;
  color: #475569;
  background: #f1f5f9;
  padding: 1px 6px;
  border-radius: 4px;
}
.trace-latency {
  margin-left: auto;
  font-size: 11px;
  color: #64748b;
}
.trace-step-row {
  font-size: 12px;
  line-height: 1.5;
  margin-top: 4px;
  color: #334155;
  word-break: break-word;
}
.trace-row-label {
  color: #64748b;
  font-weight: 500;
}
.trace-args-code {
  font-size: 11px;
  color: #0f172a;
  background: #f1f5f9;
  padding: 2px 6px;
  border-radius: 4px;
}
.trace-chunks-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.trace-chunk-tag {
  margin-right: 2px;
}
</style>
