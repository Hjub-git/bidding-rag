<template>
  <div class="workbench-page">
    <!-- 加载中 / 403 / 404 / 无标段异常态 -->
    <div v-if="projectsLoading && !selectedTender && !tenderLoadError" class="wb-loading-wrap">
      <div class="wb-state-card">
        <i class="el-icon-loading state-icon"></i>
        <h3>正在加载标段清标工作台...</h3>
        <p>正在同步招标主文件、投标档案与评审进度。</p>
      </div>
    </div>

    <div v-else-if="tenderLoadError" class="wb-state-wrap">
      <div class="wb-state-card is-error">
        <i :class="tenderLoadError.status === 403 ? 'el-icon-lock' : 'el-icon-warning-outline'" class="state-icon"></i>
        <h3>{{ tenderLoadError.status === 403 ? '无权访问该标段' : '未能打开标段工作台' }}</h3>
        <p>{{ tenderLoadError.message }}</p>
        <div class="state-actions">
          <el-button type="primary" size="small" icon="el-icon-back" @click="$router.push('/projects')">
            返回标段台账
          </el-button>
          <el-button size="small" icon="el-icon-refresh" @click="initWorkspace">重试加载</el-button>
        </div>
      </div>
    </div>

    <div v-else-if="!selectedTender" class="wb-state-wrap">
      <div class="wb-state-card">
        <i class="el-icon-folder-opened state-icon"></i>
        <h3>暂未选择招标标段</h3>
        <p>请从标段台账选择一个已开标标段，进入 5 步法定清标与辅助评标工作台。</p>
        <el-button type="primary" size="small" icon="el-icon-back" @click="$router.push('/projects')">
          前往标段台账
        </el-button>
      </div>
    </div>

    <template v-else>
      <!-- ── 顶部标段上下文栏 ── -->
      <header class="wb-context-bar">
        <div class="context-top-row">
          <div class="context-left">
            <nav class="wb-breadcrumb" aria-label="面包屑导航">
              <router-link to="/projects" class="crumb-link">
                <i class="el-icon-s-management"></i> 标段台账
              </router-link>
              <span class="crumb-sep">/</span>
              <el-select
                :value="selectedTenderId"
                filterable
                size="small"
                placeholder="快速切换标段..."
                class="tender-switcher-select"
                @change="handleQuickTenderSwitch"
              >
                <el-option
                  v-for="item in projects"
                  :key="item.id"
                  :label="formatSwitcherLabel(item)"
                  :value="item.id"
                />
              </el-select>
            </nav>

            <div class="context-title-tags">
              <span class="tender-no-badge num-tabular">
                {{ selectedTender.project_number || ('PRJ-' + selectedTender.id) }}
              </span>
              <el-tag size="mini" :type="statusTagType(selectedTender.status)">
                {{ statusText(selectedTender.status) }}
              </el-tag>
            </div>
          </div>

          <div class="context-actions">
            <el-button
              v-if="!isExpert"
              size="small"
              plain
              icon="el-icon-document-checked"
              class="ctx-secondary-btn"
              @click="$root.$emit('open-docgen', selectedTender)"
            >标前合规自查</el-button>
            <el-button
              type="primary"
              plain
              size="small"
              icon="el-icon-reading"
              @click="ragVisible = true"
            >原件溯源问答</el-button>
          </div>
        </div>

        <div class="context-meta-strip num-tabular">
          <span>{{ selectedTender.tender_method || '公开招标' }}</span>
          <span class="meta-sep">｜</span>
          <span>最高投标限价 <strong class="num-tabular">{{ budgetDisplay }}</strong></span>
          <span class="meta-sep">｜</span>
          <span>开标日期 <strong class="num-tabular">{{ formatDate(selectedTender.deadline) || '—' }}</strong></span>
          <span class="meta-sep">｜</span>
          <span>
            招标文件 <strong class="num-tabular">{{ tenderDocs.length }}</strong> 份（就绪
            <strong class="num-tabular">{{ readyDocsCount }}</strong>）
          </span>
          <template v-if="!isExpert">
            <span class="meta-sep">｜</span>
            <span class="meta-bid-count">
              已解密投标 <strong class="num-tabular" :class="{ 'warn-num': isBidShortage }">{{ bids.length }}</strong> 家
              <span v-if="isBidShortage" class="bid-shortage-badge">不足3家·流标预警</span>
            </span>
          </template>
        </div>
      </header>

      <!-- ── 主体分栏：左侧 192px 垂直步骤条 + 右侧工作画布 ── -->
      <div class="wb-workspace-body">
        <aside v-if="!isExpert" class="wb-step-rail" aria-label="法定清标五步流程">
          <div class="rail-caption">法定清标流程</div>
          <nav class="rail-steps-list">
            <button
              v-for="step in workflowSteps"
              :key="step.num"
              type="button"
              class="rail-step-btn"
              :class="{
                'is-active': activeStep === step.num,
                'is-locked': isStepLocked(step.num)
              }"
              @click="switchStep(step.num)"
            >
              <div class="rail-step-head">
                <span class="rail-step-code num-tabular">{{ step.code }}</span>
                <i v-if="isStepLocked(step.num)" class="el-icon-lock rail-lock-icon" title="未满3家或已流标，步骤已锁定"></i>
              </div>
              <div class="rail-step-title">{{ step.title }}</div>
              <div class="rail-step-sub num-tabular">{{ step.sub }}</div>
            </button>
          </nav>

          <div v-if="isStepsHardBlocked && demoStepUnlocked" class="rail-demo-footer">
            <el-tag size="mini" type="warning" effect="plain" class="demo-unlocked-tag">
              <i class="el-icon-unlock"></i> 演示解锁中
            </el-tag>
          </div>
        </aside>

        <main class="wb-canvas">
          <!-- ── 步骤 01｜标段建档与解密标书导入 ── -->
          <section v-if="!isExpert" v-show="activeStep === 1" class="step-panel-stack">
            <el-alert
              v-if="isBidShortage || isTenderCancelled"
              type="warning"
              show-icon
              :closable="false"
              class="statutory-warn-alert"
              :title="statutoryBlockTitle"
            >
              <div class="warn-alert-actions">
                <el-button size="mini" type="primary" plain icon="el-icon-plus" @click="openAddBidDialog">
                  补录投标单位
                </el-button>
                <el-button
                  v-if="selectedTender.status !== 'cancelled'"
                  size="mini"
                  type="danger"
                  plain
                  icon="el-icon-circle-close"
                  @click="handleAbortTender"
                >中止评审（标记流标）</el-button>
                <el-button
                  size="mini"
                  :type="demoStepUnlocked ? 'info' : 'warning'"
                  plain
                  :icon="demoStepUnlocked ? 'el-icon-lock' : 'el-icon-unlock'"
                  @click="toggleDemoStepUnlock"
                >{{ demoStepUnlocked ? '恢复步骤锁定' : '演示模式临时解锁步骤' }}</el-button>
              </div>
            </el-alert>

            <!-- 招标主文件管理（紧凑横向上传条 + 100% 宽文档表） -->
            <div class="panel-card">
              <div class="panel-head">
                <div>
                  <h3>招标主文件管理</h3>
                  <p>上传招标文件及补充澄清文件，系统自动切片构建页码坐标向量索引。</p>
                </div>
                <div class="panel-actions">
                  <el-button size="mini" icon="el-icon-refresh" :loading="docsLoading" @click="loadTenderDocs">刷新文档</el-button>
                  <el-button size="mini" type="primary" plain icon="el-icon-reading" @click="ragVisible = true">原件溯源问答</el-button>
                </div>
              </div>

              <el-upload
                v-if="!isExpert"
                ref="tenderUploader"
                drag
                action=""
                :accept="uploadAccept"
                :show-file-list="false"
                :disabled="uploadingTenderDoc"
                :before-upload="beforeTenderDocUpload"
                :http-request="doTenderDocUpload"
                class="tender-compact-upload"
              >
                <div class="compact-upload-inner">
                  <div class="compact-upload-left">
                    <i :class="uploadingTenderDoc ? 'el-icon-loading' : 'el-icon-upload'" class="compact-upload-icon"></i>
                    <span class="compact-upload-text">
                      {{ uploadingTenderDoc ? '正在解析并入库向量索引...' : '拖拽招标文件到此区域，或点击上传文件' }}
                    </span>
                    <span class="compact-upload-hint">支持 pdf / docx / pptx / xlsx / txt，单文件不超过 50MB</span>
                  </div>
                  <el-button size="mini" type="primary" plain :loading="uploadingTenderDoc">
                    {{ uploadingTenderDoc ? '入库中' : '选择文件' }}
                  </el-button>
                </div>
              </el-upload>

              <el-table
                v-loading="docsLoading"
                :data="tenderDocs"
                size="small"
                border
                stripe
                style="width: 100%"
                :header-cell-style="{ background: '#F7F8FA', color: '#1D2129', fontWeight: '600' }"
                empty-text="暂未上传招标主文件"
              >
                <el-table-column prop="file_name" label="文档名称" min-width="240" show-overflow-tooltip />
                <el-table-column label="解析状态" width="120" align="center">
                  <template slot-scope="scope">
                    <el-tag :type="docStatusTag(scope.row.status)" size="mini">
                      {{ docStatusText(scope.row.status) }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="切片 / 页数" width="140" align="center">
                  <template slot-scope="scope">
                    <span class="num-tabular">{{ scope.row.chunk_count || 0 }} 块</span>
                    <span v-if="scope.row.page_count" class="muted-sub num-tabular"> / {{ scope.row.page_count }} 页</span>
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="160" align="center">
                  <template slot-scope="scope">
                    <el-button type="text" size="mini" class="gov-link-btn" @click="ragVisible = true">溯源问答</el-button>
                    <el-button v-if="!isExpert" type="text" size="mini" class="danger-link" @click="removeTenderDoc(scope.row)">删除</el-button>
                  </template>
                </el-table-column>
              </el-table>
            </div>

            <!-- 已解密投标档案与文件接入 -->
            <div class="panel-card">
              <div class="panel-head">
                <div>
                  <h3 class="num-tabular">已解密投标档案导入（{{ bids.length }} 家）</h3>
                  <p>支持录入已解密投标单位、绑定投标文件正文（PDF/DOCX）及解析分项报价清单（.xlsx）。</p>
                </div>
                <div class="panel-actions">
                  <el-button size="mini" icon="el-icon-refresh" :loading="bidsLoading" @click="loadBids">刷新投标</el-button>
                  <el-button v-if="!isExpert" type="primary" size="small" icon="el-icon-plus" @click="openAddBidDialog">录入投标单位</el-button>
                </div>
              </div>

              <input
                ref="bidDocInput"
                type="file"
                accept=".pdf,.docx"
                class="hidden-file-input"
                @change="onBidDocFileSelected"
              />
              <input
                ref="quotationInput"
                type="file"
                accept=".xlsx,.xlsm"
                class="hidden-file-input"
                @change="onQuotationFileSelected"
              />

              <el-table
                v-loading="bidsLoading"
                :data="bids"
                border
                stripe
                size="small"
                style="width: 100%"
                :header-cell-style="{ background: '#F7F8FA', color: '#1D2129', fontWeight: '600' }"
                empty-text="当前标段暂无已解密投标单位"
              >
                <el-table-column prop="manufacturer_name" label="投标单位" min-width="180">
                  <template slot-scope="scope">
                    <strong>{{ scope.row.manufacturer_name || ('投标人 #' + scope.row.id) }}</strong>
                  </template>
                </el-table-column>
                <el-table-column label="投标总价（元）" width="220" align="right">
                  <template slot-scope="scope">
                    <div class="price-cell-wrap">
                      <span
                        class="num-tabular price-value"
                        :class="{ 'price-over-budget': isOverBudget(scope.row) }"
                      >¥ {{ formatMoney(scope.row.total_amount) }}</span>
                      <el-tooltip
                        v-if="isOverBudget(scope.row)"
                        content="超过最高投标限价将于初审自动废标"
                        placement="top"
                      >
                        <span class="over-budget-badge">超限价</span>
                      </el-tooltip>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="投标正文绑定" min-width="230">
                  <template slot-scope="scope">
                    <div class="file-bind-cell">
                      <div class="bind-info">
                        <el-tag v-if="hasBidDoc(scope.row)" type="success" size="mini" effect="plain">已绑定</el-tag>
                        <el-tag v-else type="info" size="mini" effect="plain">未上传</el-tag>
                        <span v-if="hasBidDoc(scope.row)" class="bind-filename" :title="bidDocLabel(scope.row)">
                          {{ bidDocLabel(scope.row) }}
                        </span>
                      </div>
                      <el-button
                        v-if="!isExpert"
                        type="text"
                        size="mini"
                        class="gov-link-btn"
                        :loading="uploadingBidDocId === scope.row.id"
                        @click="triggerBidDocSelect(scope.row)"
                      >{{ hasBidDoc(scope.row) ? '重传标书' : '上传标书' }}</el-button>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="分项报价清单 (.xlsx)" min-width="230">
                  <template slot-scope="scope">
                    <div class="file-bind-cell">
                      <div class="bind-info">
                        <el-tag v-if="quotationItemCount(scope.row) > 0" type="success" size="mini" class="num-tabular">
                          已解析 {{ quotationItemCount(scope.row) }} 个品目
                        </el-tag>
                        <el-tag v-else-if="hasQuotationUploaded(scope.row)" type="warning" size="mini" effect="plain">
                          已上传清单
                        </el-tag>
                        <el-tag v-else type="info" size="mini" effect="plain">未上传</el-tag>
                      </div>
                      <el-button
                        v-if="!isExpert"
                        type="text"
                        size="mini"
                        class="gov-link-btn"
                        :loading="uploadingQuotationBidId === scope.row.id"
                        @click="triggerQuotationSelect(scope.row)"
                      >上传报价清单(.xlsx)</el-button>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="120" align="center">
                  <template slot-scope="scope">
                    <el-button type="text" size="mini" class="gov-link-btn" @click="goComplianceForBid(scope.row)">进入初审</el-button>
                  </template>
                </el-table-column>
              </el-table>
            </div>
          </section>

          <!-- ── 步骤 02｜清标与围标串标初筛 ── -->
          <section v-if="!isExpert" v-show="activeStep === 2" class="step-panel-stack">
            <div class="panel-card">
              <div class="panel-head">
                <div>
                  <h3>清标与围标串标初筛</h3>
                  <p>穿透比对文档元数据同源性、正文独创片段雷同及分项报价规律协同作价。</p>
                </div>
              </div>
              <collusion-modal
                :inline="true"
                :tender="selectedTender"
                :tender-id="selectedTenderId"
                :tender-title="selectedTenderTitle"
              />
            </div>
          </section>

          <!-- ── 步骤 03｜初步评审（废标排雷与批量编排） ── -->
          <section v-if="!isExpert" v-show="activeStep === 3" class="step-panel-stack">
            <!-- 顶部：可折叠单行批量编排条 -->
            <div class="panel-card batch-compact-card">
              <div class="batch-single-row">
                <div class="batch-row-left">
                  <span class="batch-title">批量初审编排</span>
                  <template v-if="batchJob">
                    <el-tag size="mini" :type="batchStatusTagType(batchJob.status)">
                      {{ batchStatusText(batchJob.status) }}
                    </el-tag>
                    <div class="batch-counts num-tabular">
                      <span>总计 {{ batchJob.totalCount }}</span>
                      <span class="c-pass">已完成 {{ batchJob.completedCount }}</span>
                      <span class="c-rev">处理中 {{ batchJob.pendingCount }}</span>
                      <span class="c-fail">异常 {{ batchJob.failedCount }}</span>
                    </div>
                    <div class="batch-slim-progress">
                      <el-progress
                        :percentage="batchProgressPercent"
                        :status="batchProgressStatus"
                        :stroke-width="6"
                      />
                    </div>
                  </template>
                  <span v-else class="batch-idle-hint">尚未发起全标段批量初审任务</span>
                </div>

                <div class="batch-row-actions">
                  <el-button
                    v-if="batchJob && batchJob.items.length"
                    size="mini"
                    type="text"
                    class="gov-link-btn"
                    @click="batchDetailsExpanded = !batchDetailsExpanded"
                  >
                    {{ batchDetailsExpanded ? '收起明细' : '展开明细' }}
                    <i :class="batchDetailsExpanded ? 'el-icon-arrow-up' : 'el-icon-arrow-down'"></i>
                  </el-button>
                  <el-button
                    size="small"
                    icon="el-icon-refresh"
                    :loading="batchLoading"
                    @click="loadLatestBatchReview(true)"
                  >刷新进度</el-button>
                  <el-button
                    v-if="!isExpert"
                    type="primary"
                    size="small"
                    icon="el-icon-video-play"
                    :loading="startingBatch"
                    :disabled="!bids.length"
                    @click="startBatchReview"
                  >一键批量初审全标段</el-button>
                </div>
              </div>

              <div v-if="batchJob && batchDetailsExpanded" class="batch-details-drawer">
                <div v-if="batchJob.collusionNote" class="batch-collusion-strip">
                  <i class="el-icon-connection"></i> 串标汇合状态：{{ batchJob.collusionNote }}
                </div>
                <el-table
                  v-if="batchJob.items.length"
                  :data="batchJob.items"
                  border
                  stripe
                  size="mini"
                  style="width: 100%"
                  :header-cell-style="{ background: '#F7F8FA', color: '#1D2129', fontWeight: '600' }"
                >
                  <el-table-column label="投标单位" min-width="180">
                    <template slot-scope="scope">
                      <strong>{{ scope.row.bidderName }}</strong>
                    </template>
                  </el-table-column>
                  <el-table-column label="执行状态" width="130" align="center">
                    <template slot-scope="scope">
                      <el-tag :type="batchItemTagType(scope.row.status)" size="mini">
                        {{ batchItemStatusText(scope.row.status) }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="尝试次数" width="100" align="center">
                    <template slot-scope="scope">
                      <span class="num-tabular">{{ scope.row.attemptCount }}</span>
                      <span v-if="scope.row.maxAttempts" class="muted-sub num-tabular"> / {{ scope.row.maxAttempts }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="异常原因" min-width="240" show-overflow-tooltip>
                    <template slot-scope="scope">
                      <span :class="scope.row.errorMessage ? 'c-fail' : 'muted-sub'">
                        {{ scope.row.errorMessage || '—' }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="操作" width="120" align="center">
                    <template slot-scope="scope">
                      <el-button
                        v-if="!isExpert && isBatchItemRetryable(scope.row.status)"
                        type="warning"
                        plain
                        size="mini"
                        icon="el-icon-refresh-right"
                        :loading="retryingItemId === scope.row.itemId"
                        @click="retryBatchItem(scope.row)"
                      >手动重试</el-button>
                      <span v-else class="muted-sub">—</span>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </div>

            <!-- 下方：主从左右分栏（左侧 264px 投标人列表 + 右侧单家偏离表画布） -->
            <div v-if="!bids.length" class="panel-card">
              <div class="empty-inline-tip">
                当前标段尚未导入投标单位，请先在「01 标段建档与解密标书导入」录入投标档案并上传标书。
              </div>
            </div>

            <div v-else class="step3-master-detail">
              <!-- 左侧 264px 投标人清单面板 -->
              <aside class="md-bidder-list-panel">
                <div class="md-panel-header">
                  <span class="md-panel-title num-tabular">投标单位 ({{ mergedComplianceBidders.length }})</span>
                  <el-button
                    type="text"
                    size="mini"
                    icon="el-icon-refresh"
                    :loading="complianceSummaryLoading"
                    class="gov-link-btn"
                    @click="loadComplianceSummary"
                  >刷新</el-button>
                </div>

                <div class="md-filter-controls">
                  <el-input
                    v-model="complianceBidderKeyword"
                    size="mini"
                    clearable
                    prefix-icon="el-icon-search"
                    placeholder="搜索投标单位..."
                  />
                  <div class="md-status-pills">
                    <button
                      v-for="opt in complianceFilterOptions"
                      :key="opt.value"
                      type="button"
                      class="status-pill-btn"
                      :class="{ 'is-active': complianceStatusFilter === opt.value }"
                      @click="complianceStatusFilter = opt.value"
                    >{{ opt.label }}</button>
                  </div>
                </div>

                <div class="md-bidder-items">
                  <div v-if="!filteredComplianceBidders.length" class="md-empty-filter">
                    暂无匹配投标单位
                  </div>
                  <button
                    v-for="row in filteredComplianceBidders"
                    :key="row.bidId"
                    type="button"
                    class="md-bidder-item"
                    :class="{ 'is-selected': activeComplianceBidId === row.bidId }"
                    @click="activeComplianceBidId = row.bidId"
                  >
                    <div class="md-bidder-name" :title="row.bidderName">{{ row.bidderName }}</div>
                    <div class="md-bidder-meta">
                      <el-tag :type="complianceTagType(row.overallStatus)" size="mini" effect="plain">
                        {{ complianceStatusText(row.overallStatus) }}
                      </el-tag>
                      <span class="md-bidder-counts num-tabular">
                        <span class="c-pass">通 {{ row.passCount }}</span>
                        <span class="stat-dot">·</span>
                        <span class="c-fail">废 {{ row.failCount }}</span>
                        <span class="stat-dot">·</span>
                        <span class="c-rev">核 {{ row.reviewCount }}</span>
                      </span>
                    </div>
                  </button>
                </div>
              </aside>

              <!-- 右侧单家偏离表详情画布 -->
              <div class="md-detail-canvas">
                <div class="md-detail-topbar">
                  <div class="md-detail-title-group">
                    <strong class="md-active-name">
                      {{ (activeComplianceSummary && activeComplianceSummary.bidderName) || '请选择投标单位' }}
                    </strong>
                    <el-tag
                      v-if="activeComplianceSummary"
                      :type="complianceTagType(activeComplianceSummary.overallStatus)"
                      size="mini"
                      effect="plain"
                    >
                      {{ complianceStatusText(activeComplianceSummary.overallStatus) }}
                    </el-tag>
                  </div>
                  <div class="md-detail-actions">
                    <el-button
                      size="small"
                      icon="el-icon-refresh"
                      :loading="complianceSummaryLoading"
                      @click="loadComplianceSummary"
                    >刷新汇总</el-button>
                    <el-button
                      v-if="!isExpert && activeComplianceBidId && isActiveComplianceChecked"
                      type="primary"
                      plain
                      size="small"
                      icon="el-icon-cpu"
                      :loading="runningActiveCompliance"
                      @click="rerunActiveCompliance"
                    >重跑当前单家初审</el-button>
                  </div>
                </div>

                <div v-if="activeComplianceBidId" class="md-compliance-host">
                  <bid-compliance-modal
                    ref="compliancePanel"
                    :inline="true"
                    :bid-id="activeComplianceBidId"
                    :bid-info="activeComplianceBid"
                    @updated="onComplianceUpdated"
                    @decision-updated="onComplianceDecisionUpdated"
                  />
                </div>
                <div v-else class="empty-inline-tip">
                  请在左侧列表选择一家投标单位查看偏离表与废标排雷证据明细。
                </div>
              </div>
            </div>
          </section>

          <!-- ── 步骤 04｜详细评审（专家独立打分） ── -->
          <section v-show="activeStep === 4" class="step-panel-stack">
            <div class="panel-card evaluation-host-card">
              <el-alert
                type="info"
                show-icon
                :closable="false"
                title="详细评审法定要求：依法淘汰初步评审废标单位，仅对有效投标人开展详细评审"
                class="step4-statutory-alert"
              />
              <div class="eval-quick-strip">
                <span class="eval-hint">
                  <i class="el-icon-s-custom"></i>
                  如需向评标专家分发全屏独立打分室视图，可直接进入独立评标室页面。
                </span>
                <el-button
                  size="mini"
                  type="primary"
                  plain
                  icon="el-icon-s-custom"
                  @click="openExpertRoomPage"
                >打开独立多专家评标室</el-button>
              </div>
              <evaluation-dashboard
                :inline="true"
                :tender-id-prop="selectedTenderId"
                @report-loaded="onEvalReportLoaded"
              />
            </div>
          </section>

          <!-- ── 步骤 05｜评标报告审定与归档 ── -->
          <section v-if="!isExpert" v-show="activeStep === 5" class="step-panel-stack">
            <!-- 权威定稿状态横幅 -->
            <div v-if="evalReportReady && evalIsExpertConsensus && isArchiveComplete" class="finalization-banner is-ready">
              <div class="banner-content">
                <div class="banner-badge-row">
                  <i class="el-icon-circle-check banner-icon"></i>
                  <h3 class="banner-title">评标委员会正式定稿就绪（专家共识汇总）</h3>
                </div>
                <div class="banner-meta num-tabular">
                  <span>评标基准价：<strong>¥ {{ evalBasePriceDisplay }}</strong></span>
                  <span class="meta-sep">｜</span>
                  <span>第一中标候选人：<strong>{{ topCandidateName }}</strong></span>
                  <span class="meta-sep">｜</span>
                  <span>归档核验：<strong>4 / 4 项全部闭环</strong></span>
                </div>
              </div>
              <div class="banner-cta">
                <el-button
                  type="primary"
                  size="small"
                  icon="el-icon-download"
                  :loading="exportingFinalDocx"
                  @click="exportFinalReportDocx"
                >导出正式 Word 归档报告</el-button>
              </div>
            </div>

            <div v-else-if="evalReportReady" class="finalization-banner is-draft">
              <div class="banner-content">
                <div class="banner-badge-row">
                  <i class="el-icon-warning-outline banner-icon"></i>
                  <h3 class="banner-title">AI 试算初稿 / 尚有核验项未闭环</h3>
                </div>
                <p class="banner-desc num-tabular">{{ archivePendingSummaryText }}</p>
              </div>
              <div class="banner-cta">
                <el-button
                  size="small"
                  icon="el-icon-refresh"
                  :loading="step5Loading"
                  @click="loadStep5StatusData"
                >重新核验</el-button>
                <el-button
                  type="primary"
                  plain
                  size="small"
                  icon="el-icon-download"
                  :loading="exportingFinalDocx"
                  @click="exportFinalReportDocx"
                >导出试算初稿 (Word)</el-button>
              </div>
            </div>

            <div v-else class="finalization-banner is-pending">
              <div class="banner-content">
                <div class="banner-badge-row">
                  <i class="el-icon-info banner-icon"></i>
                  <h3 class="banner-title">尚未完成详细评审打分汇总</h3>
                </div>
                <p class="banner-desc">
                  请先前往「04 详细评审（专家独立打分）」完成专家评分汇总或评标计算，生成综合评审报告后方可审定归档。
                </p>
              </div>
              <div class="banner-cta">
                <el-button type="primary" size="small" icon="el-icon-right" @click="switchStep(4)">
                  前往 04 详细评审
                </el-button>
              </div>
            </div>

            <!-- 4 张归档核验清单卡片 -->
            <div class="panel-card">
              <div class="panel-head">
                <div>
                  <h3>评标报告审定与归档核验清单</h3>
                  <p class="num-tabular">已完成 {{ completedArchiveSteps }} / 4 项法定闭环核验</p>
                </div>
                <div class="panel-actions">
                  <el-button
                    size="small"
                    icon="el-icon-refresh"
                    :loading="step5Loading"
                    @click="loadStep5StatusData"
                  >重新核验完成度</el-button>
                </div>
              </div>

              <div v-loading="step5Loading" class="archive-checklist-grid">
                <div
                  v-for="chk in archiveChecklist"
                  :key="chk.key"
                  class="archive-check-card"
                  :class="'chk-' + chk.level"
                >
                  <div class="chk-head">
                    <div class="chk-title-wrap">
                      <span class="chk-step-tag num-tabular">{{ chk.stepLabel }}</span>
                      <strong class="chk-title">{{ chk.title }}</strong>
                    </div>
                    <el-tag :type="chk.tagType" size="mini">{{ chk.statusLabel }}</el-tag>
                  </div>
                  <p class="chk-detail num-tabular">{{ chk.detail }}</p>
                  <div class="chk-foot">
                    <el-button type="text" size="mini" class="gov-link-btn" @click="switchStep(chk.targetStep)">
                      前往{{ chk.stepLabel }} <i class="el-icon-arrow-right"></i>
                    </el-button>
                  </div>
                </div>
              </div>
            </div>

            <!-- 综合评审归档摘要 KPI -->
            <div class="panel-card">
              <div class="panel-head">
                <div>
                  <h3>综合评审归档摘要</h3>
                </div>
              </div>

              <div v-if="!evalReportReady" class="empty-inline-tip">
                尚未生成详细评审综合报告，请先在「04 详细评审（专家独立打分）」完成评标计算后再进行归档导出。
              </div>
              <div v-else class="archive-summary-box">
                <div class="archive-kpi-row">
                  <div class="archive-kpi">
                    <span class="kpi-lbl">推荐中标候选人</span>
                    <strong class="kpi-val num-tabular">{{ evalCandidateCount }} 名</strong>
                  </div>
                  <div class="archive-kpi">
                    <span class="kpi-lbl">初审废标单位</span>
                    <strong class="kpi-val num-tabular" :class="{ 'c-fail': evalDisqCount > 0 }">{{ evalDisqCount }} 家</strong>
                  </div>
                  <div class="archive-kpi">
                    <span class="kpi-lbl">待人工复核警示</span>
                    <strong class="kpi-val num-tabular" :class="{ 'c-rev': evalWarningCount > 0 }">{{ evalWarningCount }} 条</strong>
                  </div>
                  <div class="archive-kpi">
                    <span class="kpi-lbl">第一中标候选人</span>
                    <strong class="kpi-val c-brand">{{ topCandidateName }}</strong>
                  </div>
                </div>

                <div class="archive-export-bar">
                  <span class="export-tip">
                    <i class="el-icon-document"></i>
                    导出文件将包含初步评审偏离汇总、废标说明、专家评分排名与推荐意见，格式为标准 .docx。
                  </span>
                  <el-button
                    type="primary"
                    plain
                    size="small"
                    icon="el-icon-download"
                    :loading="exportingFinalDocx"
                    @click="exportFinalReportDocx"
                  >导出 Word 归档报告</el-button>
                </div>
              </div>
            </div>
          </section>
        </main>
      </div>
    </template>

    <!-- ── 录入投标单位弹窗 ── -->
    <el-dialog
      title="录入已解密投标单位"
      :visible.sync="addBidVisible"
      width="540px"
    >
      <el-form
        ref="addBidForm"
        :model="addBidForm"
        :rules="addBidRules"
        label-width="135px"
        size="small"
        @submit.native.prevent
      >
        <el-form-item v-if="manufacturers.length" label="建档方式">
          <el-radio-group v-model="addBidForm.bidderInputMode" size="mini" class="bidder-mode-switch">
            <el-radio-button label="existing">选择已有单位</el-radio-button>
            <el-radio-button label="new">输入新投标单位</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item
          v-if="manufacturers.length && addBidForm.bidderInputMode === 'existing'"
          label="投标单位"
          prop="manufacturerId"
        >
          <el-select
            v-model="addBidForm.manufacturerId"
            filterable
            clearable
            placeholder="请选择已建档投标单位"
            style="width: 100%"
          >
            <el-option
              v-for="m in manufacturers"
              :key="m.id"
              :label="m.company_name || m.companyName || m.name || ('单位 #' + m.id)"
              :value="m.id"
            />
          </el-select>
        </el-form-item>
        <template v-else>
          <el-form-item label="新投标单位名称" prop="companyName">
            <el-input
              v-model.trim="addBidForm.companyName"
              placeholder="输入新投标单位全称（由后端自动建档）"
            />
          </el-form-item>
          <el-form-item label="统一社会信用代码" prop="unifiedSocialCreditCode">
            <el-input
              v-model.trim="addBidForm.unifiedSocialCreditCode"
              placeholder="可选：18位统一社会信用代码"
            />
          </el-form-item>
        </template>
        <el-form-item label="投标总金额(元)" prop="totalAmount">
          <el-input-number
            v-model="addBidForm.totalAmount"
            :min="0"
            :precision="2"
            :controls="false"
            placeholder="如 485000"
            style="width: 100%"
          />
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="承诺交货期 / 工期" prop="deliveryPeriod">
              <el-input v-model.trim="addBidForm.deliveryPeriod" placeholder="如 30日历天" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="质保期" prop="warrantyPeriod">
              <el-input v-model.trim="addBidForm.warrantyPeriod" placeholder="如 24个月" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="投标 / 解密日期" prop="bidDate">
          <el-date-picker
            v-model="addBidForm.bidDate"
            type="date"
            value-format="yyyy-MM-dd"
            placeholder="选择日期"
            style="width: 100%"
          />
        </el-form-item>
      </el-form>
      <span slot="footer">
        <el-button size="small" @click="addBidVisible = false">取消</el-button>
        <el-button type="primary" size="small" :loading="creatingBid" @click="submitAddBid">确认录入</el-button>
      </span>
    </el-dialog>

    <!-- ── PDF 原文坐标高亮溯源问答抽屉 ── -->
    <rag-chat-drawer
      :visible.sync="ragVisible"
      :tender-id="selectedTenderId"
      :tender-label="selectedTenderTitle"
      :read-only="isExpert"
    />
  </div>
</template>

<script>
import {
  batchReviewApi,
  bidApi,
  collusionApi,
  evaluationApi,
  ragApi,
  tenderApi
} from '@/services/api'
import RagChatDrawer from '@/components/RagChatDrawer.vue'
import BidComplianceModal from '@/views/bid/BidComplianceModal.vue'
import CollusionModal from '@/views/collusion/CollusionModal.vue'
import EvaluationDashboard from '@/views/evaluation/EvaluationDashboard.vue'
import {
  UPLOAD_ACCEPT,
  uploadResultText,
  uploadTenderDocument,
  validateUploadFile
} from '@/utils/ragUpload'

const STATUS_TEXT = { open: '评审中', closed: '已截止', cancelled: '已流标/中止' }

function todayIso() {
  const d = new Date()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

function safeJsonArray(val) {
  if (Array.isArray(val)) return val
  if (typeof val === 'string' && val.trim()) {
    try {
      const parsed = JSON.parse(val)
      return Array.isArray(parsed) ? parsed : []
    } catch (e) {
      return []
    }
  }
  return []
}

export default {
  name: 'ReviewWorkbench',
  components: {
    RagChatDrawer,
    BidComplianceModal,
    CollusionModal,
    EvaluationDashboard
  },
  data() {
    return {
      projectsLoading: false,
      projects: [],
      selectedTenderId: null,
      tenderLoadError: null,
      activeStep: 1,
      demoStepUnlocked: false,

      // 步骤 1: 文档与投标
      uploadAccept: UPLOAD_ACCEPT,
      docsLoading: false,
      uploadingTenderDoc: false,
      tenderDocs: [],
      bidsLoading: false,
      bids: [],
      uploadingBidDocId: null,
      uploadingQuotationBidId: null,
      pendingTargetBid: null,
      quotationCache: {},

      // 步骤 3: 批量初审 + 主从单家偏离表
      batchLoading: false,
      startingBatch: false,
      retryingItemId: null,
      batchJobRaw: null,
      batchPollTimer: null,
      batchDetailsExpanded: false,
      complianceSummaryLoading: false,
      complianceSummaries: [],
      complianceBidderKeyword: '',
      complianceStatusFilter: 'ALL',
      complianceFilterOptions: [
        { label: '全部', value: 'ALL' },
        { label: '废标', value: 'FAIL' },
        { label: '待复核', value: 'REVIEW' },
        { label: '通过', value: 'PASS' }
      ],
      activeComplianceBidId: null,
      runningActiveCompliance: false,

      // 步骤 2 & 4 & 5 联动状态
      step5Loading: false,
      collusionReportData: null,
      evalReportData: null,
      exportingFinalDocx: false,

      // 抽屉与弹窗
      ragVisible: false,

      addBidVisible: false,
      creatingBid: false,
      manufacturers: [],
      addBidForm: {
        bidderInputMode: 'existing',
        manufacturerId: null,
        companyName: '',
        unifiedSocialCreditCode: '',
        totalAmount: null,
        deliveryPeriod: '',
        warrantyPeriod: '24个月',
        bidDate: todayIso()
      },
      addBidRules: {
        totalAmount: [
          {
            required: true,
            validator: (rule, value, callback) => {
              if (value === null || value === undefined || value === '') {
                callback(new Error('请填写投标总金额'))
                return
              }
              const num = Number(value)
              if (!Number.isFinite(num) || num < 0) {
                callback(new Error('投标总金额不能为负数'))
                return
              }
              callback()
            },
            trigger: 'blur'
          }
        ],
        warrantyPeriod: [{ required: true, message: '请填写质保期', trigger: 'blur' }],
        bidDate: [{ required: true, message: '请选择投标 / 解密日期', trigger: 'change' }]
      }
    }
  },
  computed: {
    userRole() {
      return this.$store.getters.userRole
    },
    isExpert() {
      return this.userRole === 'expert'
    },
    selectedTender() {
      if (!this.selectedTenderId) return null
      return this.projects.find(p => Number(p.id) === Number(this.selectedTenderId)) || null
    },
    selectedTenderTitle() {
      if (!this.selectedTender) return ''
      return [this.selectedTender.project_number, this.selectedTender.equipment_name]
        .filter(Boolean)
        .join(' · ')
    },
    budgetDisplay() {
      if (!this.selectedTender) return '—'
      const raw = this.selectedTender.budget_limit != null
        ? this.selectedTender.budget_limit
        : this.selectedTender.budgetLimit
      if (raw === null || raw === undefined || raw === '') return '未设定'
      return '¥ ' + this.formatMoney(raw)
    },
    readyDocsCount() {
      return this.tenderDocs.filter(d => d && d.status === 'ready').length
    },
    isBidShortage() {
      return this.bids.length < 3
    },
    isTenderCancelled() {
      return !!(this.selectedTender && this.selectedTender.status === 'cancelled')
    },
    isStepsHardBlocked() {
      return !this.isExpert && (this.isBidShortage || this.isTenderCancelled)
    },
    isStepsLocked() {
      return this.isStepsHardBlocked && !this.demoStepUnlocked
    },
    statutoryBlockTitle() {
      if (this.isTenderCancelled) {
        return `当前标段已标记为「已流标/中止」状态（有效投标 ${this.bids.length} 家），后续评审步骤已锁定`
      }
      return `《招标投标法》合规提醒：当前有效投标不足 3 家（现有 ${this.bids.length} 家），依法应予流标，步骤 02~05 已锁定`
    },
    activeComplianceBid() {
      if (!this.activeComplianceBidId) return {}
      return this.bids.find(b => b.id === this.activeComplianceBidId) || {}
    },
    mergedComplianceBidders() {
      const summaryMap = {}
      this.complianceSummaries.forEach(s => {
        const id = s.bid_id || s.bidId
        if (id != null) summaryMap[id] = s
      })
      return this.bids.map(b => {
        const sum = summaryMap[b.id] || {}
        return {
          bidId: b.id,
          bidderName: b.manufacturer_name || b.manufacturerName || sum.bidder_name || ('投标人 #' + b.id),
          overallStatus: sum.overall_status || sum.overallStatus || '',
          passCount: sum.pass_count ?? sum.passCount ?? 0,
          failCount: sum.fail_count ?? sum.failCount ?? 0,
          reviewCount: sum.review_count ?? sum.reviewCount ?? 0,
          riskCount: sum.risk_count ?? sum.riskCount ?? 0
        }
      })
    },
    filteredComplianceBidders() {
      const kw = (this.complianceBidderKeyword || '').trim().toLowerCase()
      return this.mergedComplianceBidders.filter(row => {
        if (kw && row.bidderName.toLowerCase().indexOf(kw) === -1) {
          return false
        }
        const st = String(row.overallStatus || '').toUpperCase()
        if (this.complianceStatusFilter === 'FAIL') {
          return st === 'FAIL'
        }
        if (this.complianceStatusFilter === 'REVIEW') {
          return st === 'RISK' || st === 'NEEDS_REVIEW' || Number(row.reviewCount) > 0
        }
        if (this.complianceStatusFilter === 'PASS') {
          return st === 'PASS'
        }
        return true
      })
    },
    checkedComplianceCount() {
      return this.mergedComplianceBidders.filter(b => {
        const s = String(b.overallStatus || '').toUpperCase()
        return !!s && s !== 'NOT_CHECKED' && s !== 'PENDING'
      }).length
    },
    activeComplianceSummary() {
      if (!this.activeComplianceBidId) return null
      return this.mergedComplianceBidders.find(b => b.bidId === this.activeComplianceBidId) || null
    },
    isActiveComplianceChecked() {
      const s = String((this.activeComplianceSummary && this.activeComplianceSummary.overallStatus) || '').toUpperCase()
      return !!s && s !== 'NOT_CHECKED' && s !== 'PENDING'
    },
    collusionReady() {
      const r = this.collusionReportData
      return !!(r && (r.overall_risk_level || r.overallRiskLevel))
    },
    collusionLevel() {
      const r = this.collusionReportData
      if (!r) return ''
      return String(r.overall_risk_level || r.overallRiskLevel || '').toUpperCase()
    },
    evalReportReady() {
      return !!(this.evalReportData && this.evalScoringList.length > 0)
    },
    evalIsExpertConsensus() {
      return !!(this.evalReportData && this.evalReportData.score_source === 'EXPERT_CONSENSUS')
    },
    evalScoringList() {
      if (!this.evalReportData) return []
      return safeJsonArray(this.evalReportData.scoring_summary || this.evalReportData.scoringSummary)
    },
    evalRankingList() {
      if (!this.evalReportData) return []
      return safeJsonArray(this.evalReportData.ranking_list || this.evalReportData.rankingList)
    },
    evalDisqList() {
      if (!this.evalReportData) return []
      return safeJsonArray(this.evalReportData.disqualification_summary || this.evalReportData.disqualificationSummary)
    },
    evalWarningsList() {
      if (!this.evalReportData) return []
      return safeJsonArray(this.evalReportData.manual_review_warnings || this.evalReportData.manualReviewWarnings)
    },
    evalCandidateCount() {
      return this.evalRankingList.length
    },
    evalDisqCount() {
      return this.evalDisqList.length
    },
    evalWarningCount() {
      return this.evalWarningsList.length
    },
    topCandidateName() {
      const first = this.evalRankingList[0]
      return (first && (first.bidder_name || first.bidderName)) || '—'
    },
    evalBasePriceDisplay() {
      if (!this.evalReportData) return '0.00'
      const raw = this.evalReportData.base_price !== undefined
        ? this.evalReportData.base_price
        : this.evalReportData.basePrice
      if (raw !== null && raw !== undefined && Number.isFinite(Number(raw))) {
        return this.formatMoney(raw)
      }
      const valid = this.evalScoringList.filter(s => !s.is_disqualified)
      if (valid.length > 0) {
        const minPrice = Math.min(...valid.map(v => Number(v.bid_price) || 0))
        return this.formatMoney(minPrice)
      }
      return '0.00'
    },
    workflowSteps() {
      return [
        {
          num: 1,
          code: '01',
          title: '标段建档与解密标书导入',
          sub: `${this.readyDocsCount} 文件 · ${this.bids.length} 家投标`
        },
        {
          num: 2,
          code: '02',
          title: '清标与围标串标初筛',
          sub: this.collusionReady ? this.collusionRiskText(this.collusionLevel) : '待初筛'
        },
        {
          num: 3,
          code: '03',
          title: '初步评审（废标排雷与批量编排）',
          sub: `已审 ${this.checkedComplianceCount} / ${this.bids.length} 家`
        },
        {
          num: 4,
          code: '04',
          title: '详细评审（专家独立打分）',
          sub: this.evalReportReady ? '评审已汇总' : '待打分'
        },
        {
          num: 5,
          code: '05',
          title: '评标报告审定与归档',
          sub: `${this.completedArchiveSteps} / 4 项就绪`
        }
      ]
    },
    completedArchiveSteps() {
      let count = 0
      if (this.readyDocsCount > 0 && this.bids.length >= 3) count += 1
      if (this.collusionReady) count += 1
      if (this.bids.length > 0 && this.checkedComplianceCount >= this.bids.length) count += 1
      if (this.evalReportReady) count += 1
      return count
    },
    isArchiveComplete() {
      return this.completedArchiveSteps === 4
    },
    archivePendingSummaryText() {
      const gaps = []
      if (!this.evalIsExpertConsensus) {
        gaps.push('当前综合报告为 AI 辅助试算初稿，尚需多专家完成独立打分汇总')
      }
      if (!this.isArchiveComplete) {
        gaps.push(`归档核验清单仅完成 ${this.completedArchiveSteps} / 4 项`)
      }
      return gaps.length
        ? gaps.join('；') + '，请核对下方未闭环项目后再导出正式定稿报告。'
        : '请确认下方核验清单状态。'
    },
    archiveChecklist() {
      const docReady = this.readyDocsCount > 0
      const bidCountOk = this.bids.length >= 3
      const bidFilesOk = this.bids.length > 0 && this.bids.every(b => this.hasBidDoc(b))
      const step1Ok = docReady && bidCountOk && bidFilesOk
      const step1Warn = docReady && this.bids.length > 0 && !step1Ok

      const compTotal = this.bids.length
      const compDone = this.checkedComplianceCount
      const compFail = this.mergedComplianceBidders.filter(b => String(b.overallStatus).toUpperCase() === 'FAIL').length
      const compReview = this.mergedComplianceBidders.reduce((acc, b) => acc + (Number(b.reviewCount) || 0), 0)
      const step3Ok = compTotal > 0 && compDone >= compTotal && compReview === 0

      return [
        {
          key: 'materials',
          stepLabel: '步骤 01',
          targetStep: 1,
          title: '标书齐全性核验',
          level: step1Ok ? 'ok' : (step1Warn ? 'warn' : 'pending'),
          tagType: step1Ok ? 'success' : (step1Warn ? 'warning' : 'info'),
          statusLabel: step1Ok ? '齐全就绪' : (step1Warn ? '存在缺项/不足3家' : '待完善'),
          detail: `招标文件就绪 ${this.readyDocsCount} 份；已解密投标 ${this.bids.length} 家（已绑正文 ${this.bids.filter(b => this.hasBidDoc(b)).length} 家）。`
        },
        {
          key: 'collusion',
          stepLabel: '步骤 02',
          targetStep: 2,
          title: '清标与围标串标初筛',
          level: this.collusionReady ? (this.collusionLevel === 'HIGH' ? 'warn' : 'ok') : 'pending',
          tagType: this.collusionReady ? (this.collusionLevel === 'HIGH' ? 'danger' : (this.collusionLevel === 'MEDIUM' ? 'warning' : 'success')) : 'info',
          statusLabel: this.collusionReady ? `已排查（${this.collusionRiskText(this.collusionLevel)}）` : '未执行',
          detail: this.collusionReady
            ? (this.collusionReportData.summary || '已完成报价规律、正文独创雷同与元数据同源性排查。')
            : '尚未执行标段级围标串标穿透初筛。'
        },
        {
          key: 'compliance',
          stepLabel: '步骤 03',
          targetStep: 3,
          title: '初步评审偏离核对',
          level: step3Ok ? 'ok' : (compDone > 0 ? 'warn' : 'pending'),
          tagType: step3Ok ? 'success' : (compDone > 0 ? 'warning' : 'info'),
          statusLabel: compTotal > 0 ? `已审 ${compDone}/${compTotal} 家` : '无投标',
          detail: `废标/负偏离预警 ${compFail} 家，待人工复核存疑条款 ${compReview} 项。`
        },
        {
          key: 'evaluation',
          stepLabel: '步骤 04',
          targetStep: 4,
          title: '详细评审汇总核验',
          level: this.evalReportReady ? 'ok' : 'pending',
          tagType: this.evalReportReady ? 'success' : 'info',
          statusLabel: this.evalReportReady ? (this.evalIsExpertConsensus ? '专家共识已汇总' : '试算初稿已生成') : '待评标汇总',
          detail: this.evalReportReady
            ? `已汇总 ${this.evalScoringList.length} 家评审得分，推荐第一候选人：${this.topCandidateName}。`
            : '尚未生成综合评审得分报告，暂不可导出正式 Word 归档文件。'
        }
      ]
    },
    batchJob() {
      return this.normalizeBatchJob(this.batchJobRaw)
    },
    batchProgressPercent() {
      if (!this.batchJob) return 0
      return this.batchJob.progress
    },
    batchProgressStatus() {
      if (!this.batchJob) return undefined
      const st = String(this.batchJob.status || '').toUpperCase()
      if (st === 'FAILED' || st === 'PARTIAL_FAILED') return 'exception'
      if (st === 'COMPLETED' && this.batchJob.failedCount === 0) return 'success'
      return undefined
    }
  },
  watch: {
    selectedTender: {
      immediate: true,
      handler(val) {
        if (this.$store) {
          this.$store.commit('SET_ACTIVE_TENDER', val || null)
        }
      }
    },
    '$route.params.tenderId'(newVal, oldVal) {
      if (String(newVal || '') === String(oldVal || '')) return
      this.demoStepUnlocked = false
      this.batchDetailsExpanded = false
      this.tenderLoadError = null
      this.resolveTenderFromRoute(newVal)
    }
  },
  created() {
    if (this.isExpert) {
      this.activeStep = 4
    }
    this.initWorkspace()
  },
  beforeDestroy() {
    this.clearBatchPollTimer()
    if (this.$store) {
      this.$store.commit('SET_ACTIVE_TENDER', null)
    }
  },
  methods: {
    statusText(st) {
      return STATUS_TEXT[st] || st || '—'
    },
    statusTagType(st) {
      if (st === 'open') return 'success'
      if (st === 'closed') return 'warning'
      if (st === 'cancelled') return 'danger'
      return 'info'
    },
    formatSwitcherLabel(item) {
      if (!item) return ''
      const no = item.project_number || ('PRJ-' + item.id)
      const name = item.equipment_name || '未命名标段'
      return `${no} · ${name}`
    },
    formatDate(val) {
      if (!val) return ''
      return String(val).slice(0, 10)
    },
    formatMoney(val) {
      if (val === null || val === undefined || val === '') return '0.00'
      const num = Number(val)
      if (!Number.isFinite(num)) return String(val)
      return num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    },
    isOverBudget(row) {
      if (!row || !this.selectedTender) return false
      const rawLimit = this.selectedTender.budget_limit != null
        ? this.selectedTender.budget_limit
        : this.selectedTender.budgetLimit
      const limit = Number(rawLimit)
      const amount = Number(row.total_amount != null ? row.total_amount : row.totalAmount)
      return Number.isFinite(limit) && limit > 0 && Number.isFinite(amount) && amount > limit
    },
    isStepLocked(stepNum) {
      return this.isStepsLocked && stepNum >= 2
    },
    toggleDemoStepUnlock() {
      this.demoStepUnlocked = !this.demoStepUnlocked
      if (this.demoStepUnlocked) {
        this.$message.info('已开启演示模式临时解锁，可预览步骤 02~05（切换标段后将自动恢复锁定）')
      } else {
        if (this.activeStep >= 2) {
          this.activeStep = 1
        }
        this.$message.info('已恢复法定步骤锁定')
      }
    },
    switchStep(stepNum) {
      if (!this.isExpert && this.isStepLocked(stepNum)) {
        const notice = this.isTenderCancelled
          ? '当前标段已标记为流标/中止，步骤 02~05 已依法锁定；如需演练后续流程，请先在「01 标段建档」开启演示模式临时解锁。'
          : `《招标投标法》规定有效投标不足 3 家（当前仅 ${this.bids.length} 家）应予流标，步骤 02~05 已锁定；请补录投标单位或开启「演示模式临时解锁步骤」。`
        this.$message.warning(notice)
        return
      }
      this.activeStep = stepNum
      if (stepNum === 3) {
        this.loadComplianceSummary()
        this.loadLatestBatchReview(false)
      } else if (stepNum === 5) {
        this.loadStep5StatusData()
      }
    },
    handleQuickTenderSwitch(tenderId) {
      if (!tenderId || Number(tenderId) === Number(this.selectedTenderId)) return
      this.$router.push('/projects/' + tenderId)
    },

    // ── 标段列表加载与路由解析 ──
    async initWorkspace() {
      this.projectsLoading = true
      this.tenderLoadError = null
      try {
        await this.fetchProjectList()
        const routeId = this.$route && this.$route.params && this.$route.params.tenderId
        await this.resolveTenderFromRoute(routeId)
      } finally {
        this.projectsLoading = false
      }
    },
    async fetchProjectList() {
      try {
        let list = []
        if (this.userRole === 'admin') {
          const res = await tenderApi.getTenders({ page: 1, pageSize: 100 })
          if (Array.isArray(res)) {
            list = res
          } else if (res && Array.isArray(res.items)) {
            list = res.items
          } else if (res && Array.isArray(res.list)) {
            list = res.list
          } else if (res && Array.isArray(res.records)) {
            list = res.records
          }
        } else {
          const res = await tenderApi.getMyTenders()
          list = Array.isArray(res) ? res : []
        }
        this.projects = list
      } catch (e) {
        this.projects = []
      }
    },
    async resolveTenderFromRoute(routeTenderId) {
      this.tenderLoadError = null
      if (routeTenderId !== undefined && routeTenderId !== null && String(routeTenderId).trim() !== '') {
        const numericId = Number(routeTenderId)
        const existing = this.projects.find(p => Number(p.id) === numericId)
        if (existing) {
          this.selectProject(existing)
          return
        }
        this.projectsLoading = true
        try {
          const detail = await tenderApi.getTenderDetail(routeTenderId)
          if (detail && detail.id) {
            const already = this.projects.some(p => Number(p.id) === Number(detail.id))
            if (!already) {
              this.projects = [detail, ...this.projects]
            }
            this.selectProject(detail)
          } else {
            this.selectedTenderId = null
            this.tenderLoadError = { status: 404, message: '未找到对应的招标标段记录。' }
          }
        } catch (err) {
          this.selectedTenderId = null
          const status = err && err.response && err.response.status
          const serverMsg = err && err.response && err.response.data && err.response.data.message
          if (status === 403) {
            this.tenderLoadError = {
              status: 403,
              message: serverMsg || '您暂无权限查看该招标标段，或未获评标抽签指派。'
            }
          } else if (status === 404) {
            this.tenderLoadError = {
              status: 404,
              message: serverMsg || '该招标标段不存在或已被移除，请返回标段台账重新选择。'
            }
          } else {
            this.tenderLoadError = {
              status: status || 500,
              message: serverMsg || (err && err.message) || '加载标段详情失败，请稍后重试。'
            }
          }
        } finally {
          this.projectsLoading = false
        }
        return
      }

      if (this.projects.length > 0) {
        this.selectProject(this.projects[0])
      } else {
        this.selectedTenderId = null
      }
    },
    selectProject(item) {
      if (!item || !item.id) return
      if (Number(this.selectedTenderId) === Number(item.id)) return
      this.clearBatchPollTimer()
      this.demoStepUnlocked = false
      this.batchDetailsExpanded = false
      this.tenderLoadError = null
      this.selectedTenderId = item.id
      this.activeStep = this.isExpert ? 4 : 1
      this.tenderDocs = []
      this.bids = []
      this.complianceSummaries = []
      this.complianceBidderKeyword = ''
      this.complianceStatusFilter = 'ALL'
      this.activeComplianceBidId = null
      this.batchJobRaw = null
      this.collusionReportData = null
      this.evalReportData = null
      this.loadProjectWorkspaceData()
    },
    async loadProjectWorkspaceData() {
      if (!this.selectedTenderId) return
      if (this.isExpert) {
        this.activeStep = 4
        await this.loadTenderDocs()
        return
      }
      await Promise.all([
        this.loadTenderDocs(),
        this.loadBids(),
        this.loadComplianceSummary(),
        this.loadLatestBatchReview(false),
        this.loadStep5StatusData()
      ])
    },

    // ── 步骤 1: 流标中止与文件管理 ──
    async handleAbortTender() {
      if (!this.selectedTender) return
      try {
        await this.$confirm(
          `当前标段有效投标不足 3 家（现有 ${this.bids.length} 家），确认依法中止评审并标记为流标状态？`,
          '流标中止确认',
          {
            type: 'warning',
            confirmButtonText: '确认流标中止',
            cancelButtonText: '继续留在本页'
          }
        )
      } catch (e) {
        return
      }
      try {
        await tenderApi.updateTender(this.selectedTender.id, { status: 'cancelled' })
        this.$message.success('已依法标记本标段为流标/中止状态')
        const updatedProjects = this.projects.map(p => (
          Number(p.id) === Number(this.selectedTender.id)
            ? Object.assign({}, p, { status: 'cancelled' })
            : p
        ))
        this.projects = updatedProjects
      } catch (e) {
        const msg = (e.response && e.response.data && e.response.data.message) || e.message || '更新标段状态失败'
        this.$message.error(msg)
      }
    },
    async loadTenderDocs() {
      if (!this.selectedTenderId) return
      this.docsLoading = true
      try {
        const res = await ragApi.listDocuments(this.selectedTenderId)
        this.tenderDocs = Array.isArray(res) ? res : []
      } catch (e) {
        this.tenderDocs = []
      } finally {
        this.docsLoading = false
      }
    },
    docStatusTag(st) {
      if (st === 'ready') return 'success'
      if (st === 'failed') return 'danger'
      return 'warning'
    },
    docStatusText(st) {
      if (st === 'ready') return '已入库'
      if (st === 'failed') return '解析失败'
      if (st === 'ingesting') return '解析中'
      return st || '处理中'
    },
    beforeTenderDocUpload(file) {
      const err = validateUploadFile(file)
      if (err) {
        this.$message.error(err)
        return false
      }
      return true
    },
    async doTenderDocUpload(options) {
      this.uploadingTenderDoc = true
      try {
        const doc = await uploadTenderDocument(this.selectedTenderId, options.file)
        this.$message.success(uploadResultText(doc))
        await this.loadTenderDocs()
        return doc
      } catch (e) {
        this.$message.error(e.message || '上传招标文件失败')
        throw e
      } finally {
        this.uploadingTenderDoc = false
      }
    },
    async removeTenderDoc(doc) {
      if (!doc || !doc.doc_id) return
      try {
        await this.$confirm(`确定删除招标文档「${doc.file_name}」及其向量索引？`, '确认删除', {
          type: 'warning',
          confirmButtonText: '确定',
          cancelButtonText: '取消'
        })
      } catch (e) {
        return
      }
      try {
        await ragApi.deleteDocument(this.selectedTenderId, doc.doc_id)
        this.$message.success('文档已删除')
        await this.loadTenderDocs()
      } catch (e) {
        const msg = (e.response && e.response.data && e.response.data.message) || e.message || '删除文档失败'
        this.$message.error(msg)
      }
    },

    // ── 投标档案与文件接入 ──
    async loadBids() {
      if (!this.selectedTenderId) return
      this.bidsLoading = true
      try {
        const res = await bidApi.getBids({ tenderProjectId: this.selectedTenderId })
        this.bids = Array.isArray(res) ? res : []
        if (this.bids.length > 0) {
          const exists = this.bids.some(b => b.id === this.activeComplianceBidId)
          if (!exists) {
            this.activeComplianceBidId = this.bids[0].id
          }
        } else {
          this.activeComplianceBidId = null
        }
      } catch (e) {
        this.bids = []
      } finally {
        this.bidsLoading = false
      }
    },
    hasBidDoc(row) {
      if (!row) return false
      const ref = row.bid_document || row.bidDocument || ''
      return String(ref).trim().length > 0
    },
    bidDocLabel(row) {
      const ref = String((row && (row.bid_document || row.bidDocument)) || '').trim()
      if (!ref) return ''
      if (ref.indexOf('doc:') === 0) {
        const secondColon = ref.indexOf(':', 4)
        if (secondColon !== -1 && secondColon + 1 < ref.length) {
          return ref.slice(secondColon + 1)
        }
      }
      return ref
    },
    quotationItemCount(row) {
      if (!row) return 0
      const cached = this.quotationCache[row.id]
      if (cached && cached.itemCount != null) {
        return Number(cached.itemCount) || 0
      }
      const raw = row.quotation_item_count != null
        ? row.quotation_item_count
        : (row.quotationItemCount != null ? row.quotationItemCount : row.quotation_count)
      if (raw != null) return Number(raw) || 0
      if (Array.isArray(row.quotation_items)) return row.quotation_items.length
      if (Array.isArray(row.quotationItems)) return row.quotationItems.length
      return 0
    },
    hasQuotationUploaded(row) {
      if (!row) return false
      if (this.quotationCache[row.id]) return true
      return !!(
        row.quotation_file_name ||
        row.quotationFileName ||
        row.quotation_file ||
        row.quotationFile ||
        row.has_quotation
      )
    },
    triggerBidDocSelect(bid) {
      this.pendingTargetBid = bid
      const input = this.$refs.bidDocInput
      if (input) {
        input.value = ''
        input.click()
      }
    },
    async onBidDocFileSelected(event) {
      const file = event.target && event.target.files && event.target.files[0]
      const target = this.pendingTargetBid
      this.pendingTargetBid = null
      if (!file || !target) return

      const lower = (file.name || '').toLowerCase()
      if (!lower.endsWith('.pdf') && !lower.endsWith('.docx')) {
        this.$message.error('投标正文仅支持 .pdf 或 .docx 格式')
        return
      }
      if (file.size > 50 * 1024 * 1024) {
        this.$message.error('文件大小不能超过 50MB')
        return
      }

      this.uploadingBidDocId = target.id
      try {
        const res = await bidApi.uploadBidDocument(target.id, file)
        const chunks = res && (res.chunkCount ?? res.chunk_count ?? 0)
        this.$message.success(`投标正文已上传绑定（入库 ${chunks} 条切片）`)
        await this.loadBids()
      } catch (e) {
        const msg = (e.response && e.response.data && e.response.data.message) || e.message || '上传投标文件失败'
        this.$message.error(msg)
      } finally {
        this.uploadingBidDocId = null
      }
    },
    triggerQuotationSelect(bid) {
      this.pendingTargetBid = bid
      const input = this.$refs.quotationInput
      if (input) {
        input.value = ''
        input.click()
      }
    },
    async onQuotationFileSelected(event) {
      const file = event.target && event.target.files && event.target.files[0]
      const target = this.pendingTargetBid
      this.pendingTargetBid = null
      if (!file || !target) return

      const lower = (file.name || '').toLowerCase()
      if (!lower.endsWith('.xlsx') && !lower.endsWith('.xlsm')) {
        this.$message.error('分项报价清单仅支持 .xlsx 或 .xlsm 格式')
        return
      }
      if (file.size > 50 * 1024 * 1024) {
        this.$message.error('文件大小不能超过 50MB')
        return
      }

      this.uploadingQuotationBidId = target.id
      try {
        const res = await bidApi.uploadQuotation(target.id, file)
        const count = Number(
          (res && (res.item_count ?? res.itemCount ?? res.items_count ?? res.parsed_count ?? res.count)) ||
          (Array.isArray(res && res.items) ? res.items.length : 0)
        ) || 0
        this.$set(this.quotationCache, target.id, {
          itemCount: count,
          fileName: file.name
        })
        this.$message.success(
          count > 0
            ? `分项报价清单上传成功，已解析 ${count} 个品目`
            : '分项报价清单上传成功'
        )
        await this.loadBids()
      } catch (e) {
        const msg = (e.response && e.response.data && e.response.data.message) || e.message || '上传报价清单失败'
        this.$message.error(msg)
      } finally {
        this.uploadingQuotationBidId = null
      }
    },
    goComplianceForBid(bid) {
      if (!bid || !bid.id) return
      if (!this.isExpert && this.isStepLocked(3)) {
        this.switchStep(3)
        return
      }
      this.activeComplianceBidId = bid.id
      this.switchStep(3)
    },

    // ── 步骤 3: 批量初审编排与死信重试 ──
    normalizeBatchJob(raw) {
      if (!raw || typeof raw !== 'object') return null
      const jobId = raw.job_id ?? raw.jobId ?? raw.id
      if (!jobId && !Array.isArray(raw.items) && !Array.isArray(raw.bid_items)) return null

      const bidNameMap = {}
      this.bids.forEach(b => {
        bidNameMap[b.id] = b.manufacturer_name || b.manufacturerName || ('投标人 #' + b.id)
      })

      const rawItems = Array.isArray(raw.items)
        ? raw.items
        : (Array.isArray(raw.bid_items) ? raw.bid_items : (Array.isArray(raw.tasks) ? raw.tasks : []))

      const items = rawItems.map((it, idx) => {
        const bidId = it.bid_id ?? it.bidId
        const itemId = it.item_id ?? it.itemId ?? it.id ?? idx
        const status = String(it.status || 'PENDING').toUpperCase()
        return {
          itemId,
          bidId,
          bidderName: it.bidder_name || it.bidderName || it.manufacturer_name || bidNameMap[bidId] || ('投标人 #' + (bidId || itemId)),
          status,
          attemptCount: Number(it.attempt_count ?? it.attemptCount ?? it.attempts ?? it.retry_count ?? 0) || 0,
          maxAttempts: it.max_attempts ?? it.maxAttempts ?? null,
          errorMessage: it.error_message || it.errorMessage || it.last_error || it.lastError || it.failure_reason || ''
        }
      })

      const totalCount = Number(raw.total_items ?? raw.totalItems ?? raw.total ?? items.length) || 0
      const completedCount = raw.completed_items != null || raw.completedItems != null
        ? Number(raw.completed_items ?? raw.completedItems) || 0
        : items.filter(i => i.status === 'COMPLETED' || i.status === 'SUCCEEDED').length
      const failedCount = raw.failed_items != null || raw.failedItems != null || raw.dead_letter_items != null
        ? (Number(raw.failed_items ?? raw.failedItems ?? 0) + Number(raw.dead_letter_items ?? raw.deadLetterItems ?? 0))
        : items.filter(i => i.status === 'DEAD_LETTER' || i.status === 'FAILED').length
      const pendingCount = Math.max(0, totalCount - completedCount - failedCount)

      let progress = 0
      if (raw.progress != null && Number.isFinite(Number(raw.progress))) {
        progress = Math.max(0, Math.min(100, Math.round(Number(raw.progress))))
      } else if (totalCount > 0) {
        progress = Math.round(((completedCount + failedCount) / totalCount) * 100)
      }

      const status = String(raw.status || 'PENDING').toUpperCase()
      const collusionStatus = String(raw.collusion_status || raw.collusionStatus || '').toUpperCase()
      const rawCollusionMsg = raw.collusion_message || raw.collusionMessage || ''
      const mappedCollusionMsg = rawCollusionMsg
        ? (this.isRawEnumText(rawCollusionMsg) ? this.collusionConvergenceText(rawCollusionMsg) : rawCollusionMsg)
        : ''
      const collusionNote = mappedCollusionMsg ||
        (raw.collusion_triggered || raw.collusionTriggered ? '已自动汇合串标' : '') ||
        (collusionStatus ? this.collusionConvergenceText(collusionStatus) : '')

      return {
        jobId,
        status,
        totalCount,
        completedCount,
        failedCount,
        pendingCount,
        progress,
        collusionNote,
        items
      }
    },
    isRawEnumText(val) {
      return /^[A-Z][A-Z0-9_]+$/.test(String(val || '').trim())
    },
    collusionRiskText(lvl) {
      const s = String(lvl || '').toUpperCase()
      if (s === 'HIGH') return '高风险'
      if (s === 'MEDIUM') return '中风险'
      if (s === 'LOW' || s === 'NORMAL') return '低风险'
      return '待初筛'
    },
    collusionConvergenceText(st) {
      const s = String(st || '').toUpperCase()
      if (s === 'WAITING_ITEMS') return '等待初审汇合'
      if (s === 'TRIGGERED') return '已自动汇合串标'
      if (s === 'SKIPPED') return '未触发'
      if (s === 'FAILED') return '汇合异常'
      if (s === 'RUNNING') return '串标核查中'
      if (s === 'COMPLETED') return '串标核查已完成'
      return '等待初审汇合'
    },
    complianceStatusText(st) {
      const s = String(st || '').toUpperCase()
      if (!s || s === 'NOT_CHECKED' || s === 'PENDING') return '待审查'
      if (s === 'PASS') return '通过'
      if (s === 'FAIL') return '废标风险'
      if (s === 'RISK') return '待复核'
      if (s === 'NEEDS_REVIEW') return '待人工复核'
      return '待审查'
    },
    isBatchTerminal(job) {
      if (!job) return true
      const st = String(job.status || '').toUpperCase()
      if (st === 'COMPLETED' || st === 'PARTIAL_FAILED' || st === 'FAILED' || st === 'CANCELLED') {
        return true
      }
      if (
        job.items.length > 0 &&
        job.pendingCount === 0 &&
        st !== 'RUNNING' &&
        st !== 'PENDING' &&
        st !== 'QUEUED' &&
        st !== 'CONVERGING' &&
        st !== 'COLLUSION_RUNNING'
      ) {
        return true
      }
      return false
    },
    batchStatusTagType(st) {
      const s = String(st || '').toUpperCase()
      if (s === 'COMPLETED') return 'success'
      if (s === 'FAILED' || s === 'PARTIAL_FAILED' || s === 'DEAD_LETTER') return 'danger'
      if (s === 'RUNNING' || s === 'CONVERGING' || s === 'COLLUSION_RUNNING') return 'primary'
      return 'warning'
    },
    batchStatusText(st) {
      const s = String(st || '').toUpperCase()
      if (s === 'QUEUED' || s === 'PENDING') return '排队中'
      if (s === 'RUNNING') return '初审中'
      if (s === 'CONVERGING' || s === 'COLLUSION_RUNNING') return '汇合串标分析中'
      if (s === 'COMPLETED') return '已完成'
      if (s === 'PARTIAL_FAILED') return '部分异常'
      if (s === 'FAILED') return '执行失败'
      if (s === 'DEAD_LETTER') return '需人工重试'
      if (s === 'CANCELLED') return '已取消'
      return '处理中'
    },
    batchItemStatusText(st) {
      const s = String(st || '').toUpperCase()
      if (s === 'QUEUED' || s === 'PENDING') return '排队中'
      if (s === 'RUNNING') return '初审中'
      if (s === 'COMPLETED' || s === 'SUCCEEDED') return '已完成'
      if (s === 'PARTIAL_FAILED') return '部分异常'
      if (s === 'FAILED') return '执行失败'
      if (s === 'DEAD_LETTER') return '需人工重试'
      return '处理中'
    },
    batchItemTagType(st) {
      const s = String(st || '').toUpperCase()
      if (s === 'COMPLETED' || s === 'SUCCEEDED') return 'success'
      if (s === 'DEAD_LETTER' || s === 'FAILED') return 'danger'
      if (s === 'RUNNING') return 'primary'
      return 'info'
    },
    isBatchItemRetryable(st) {
      const s = String(st || '').toUpperCase()
      return s === 'DEAD_LETTER' || s === 'FAILED'
    },
    clearBatchPollTimer() {
      if (this.batchPollTimer) {
        clearInterval(this.batchPollTimer)
        this.batchPollTimer = null
      }
    },
    syncBatchAutoExpand() {
      if (this.batchJob && this.batchJob.failedCount > 0) {
        this.batchDetailsExpanded = true
      }
    },
    async loadLatestBatchReview(showErrors = false) {
      if (!this.selectedTenderId) return
      this.batchLoading = true
      try {
        const res = await batchReviewApi.getLatestBatchReview(this.selectedTenderId)
        this.batchJobRaw = res || null
        this.syncBatchAutoExpand()
        if (this.batchJob && !this.isBatchTerminal(this.batchJob)) {
          this.startBatchPolling(this.batchJob.jobId)
        }
      } catch (e) {
        if (showErrors && (!e.response || e.response.status !== 404)) {
          const msg = (e.response && e.response.data && e.response.data.message) || e.message || '获取批量初审任务失败'
          this.$message.error(msg)
        }
      } finally {
        this.batchLoading = false
      }
    },
    async startBatchReview() {
      if (!this.selectedTenderId) return
      this.startingBatch = true
      try {
        const res = await batchReviewApi.startBatchReview(this.selectedTenderId)
        this.batchJobRaw = res || null
        this.syncBatchAutoExpand()
        this.$message.success('已发起全标段批量初审任务')
        const jobId = this.batchJob && this.batchJob.jobId
        if (jobId) {
          this.startBatchPolling(jobId)
        }
      } catch (e) {
        const msg = (e.response && e.response.data && e.response.data.message) || e.message || '发起批量初审失败'
        this.$message.error(msg)
      } finally {
        this.startingBatch = false
      }
    },
    startBatchPolling(jobId) {
      if (!jobId) return
      this.clearBatchPollTimer()
      this.batchPollTimer = setInterval(async () => {
        try {
          const res = await batchReviewApi.getBatchReview(jobId)
          if (!res) return
          this.batchJobRaw = res
          this.syncBatchAutoExpand()
          if (this.isBatchTerminal(this.batchJob)) {
            this.clearBatchPollTimer()
            await this.loadComplianceSummary()
            if (this.$refs.compliancePanel && typeof this.$refs.compliancePanel.loadReport === 'function') {
              this.$refs.compliancePanel.loadReport()
            }
            await this.loadStep5StatusData()
          }
        } catch (e) {
          // 轮询瞬时异常静默重试
        }
      }, 2000)
    },
    async retryBatchItem(item) {
      if (!this.batchJob || !this.batchJob.jobId || !item || item.itemId == null) return
      this.retryingItemId = item.itemId
      try {
        await batchReviewApi.retryBatchItem(this.batchJob.jobId, item.itemId)
        this.$message.success(`已重新投递「${item.bidderName}」初审任务`)
        const latest = await batchReviewApi.getBatchReview(this.batchJob.jobId)
        this.batchJobRaw = latest || this.batchJobRaw
        this.syncBatchAutoExpand()
        this.startBatchPolling(this.batchJob.jobId)
      } catch (e) {
        const msg = (e.response && e.response.data && e.response.data.message) || e.message || '手动重试失败'
        this.$message.error(msg)
      } finally {
        this.retryingItemId = null
      }
    },

    // ── 合规汇总与联动 ──
    async loadComplianceSummary() {
      if (!this.selectedTenderId) return
      this.complianceSummaryLoading = true
      try {
        const res = await bidApi.getTenderComplianceSummary(this.selectedTenderId)
        this.complianceSummaries = Array.isArray(res) ? res : []
      } catch (e) {
        this.complianceSummaries = []
      } finally {
        this.complianceSummaryLoading = false
      }
    },
    complianceTagType(st) {
      const s = String(st || '').toUpperCase()
      if (s === 'PASS') return 'success'
      if (s === 'FAIL') return 'danger'
      if (s === 'RISK' || s === 'NEEDS_REVIEW') return 'warning'
      return 'info'
    },
    async rerunActiveCompliance() {
      const panel = this.$refs.compliancePanel
      if (!panel || typeof panel.triggerReanalyze !== 'function') return
      this.runningActiveCompliance = true
      try {
        await panel.triggerReanalyze()
      } finally {
        this.runningActiveCompliance = false
      }
    },
    onComplianceUpdated() {
      this.loadComplianceSummary()
    },
    onComplianceDecisionUpdated() {
      this.loadComplianceSummary()
    },

    // ── 步骤 5: 审定归档核验 ──
    async loadStep5StatusData() {
      if (!this.selectedTenderId) return
      this.step5Loading = true
      try {
        const [colRes, evalRes] = await Promise.all([
          collusionApi.getCollusionReport(this.selectedTenderId).catch(() => null),
          evaluationApi.getReport(this.selectedTenderId).catch(() => null)
        ])
        this.collusionReportData = colRes || null
        this.evalReportData = evalRes || null
      } finally {
        this.step5Loading = false
      }
    },
    onEvalReportLoaded(report) {
      this.evalReportData = report || null
    },
    async exportFinalReportDocx() {
      if (!this.selectedTenderId) return
      this.exportingFinalDocx = true
      try {
        const prefix = (this.selectedTender && this.selectedTender.project_number) || ('标段' + this.selectedTenderId)
        const fileName = `${prefix}_评标委员会综合评审报告.docx`
        await evaluationApi.downloadDocx(this.selectedTenderId, fileName)
        this.$message.success('正式 Word《评标委员会综合评审报告》导出成功')
      } catch (e) {
        this.$message.error('导出评标报告失败: ' + (e.message || '未知错误'))
      } finally {
        this.exportingFinalDocx = false
      }
    },

    // ── 录入投标单位 ──
    async openAddBidDialog() {
      this.addBidForm = {
        bidderInputMode: 'existing',
        manufacturerId: null,
        companyName: '',
        unifiedSocialCreditCode: '',
        totalAmount: null,
        deliveryPeriod: '',
        warrantyPeriod: '24个月',
        bidDate: todayIso()
      }
      this.addBidVisible = true
      try {
        const res = await bidApi.getManufacturers()
        this.manufacturers = Array.isArray(res) ? res : []
      } catch (e) {
        this.manufacturers = []
      }
      if (!this.manufacturers.length) {
        this.addBidForm.bidderInputMode = 'new'
      }
    },
    submitAddBid() {
      if (!this.selectedTenderId) return
      const useExisting = this.manufacturers.length > 0 && this.addBidForm.bidderInputMode === 'existing'
      if (useExisting && !this.addBidForm.manufacturerId) {
        this.$message.warning('请选择已建档投标单位')
        return
      }
      if (!useExisting && !this.addBidForm.companyName) {
        this.$message.warning('请输入新投标单位名称')
        return
      }
      this.$refs.addBidForm.validate(async valid => {
        if (!valid) return
        this.creatingBid = true
        try {
          const payload = {
            tender_project_id: this.selectedTenderId,
            total_amount: this.addBidForm.totalAmount,
            delivery_period: this.addBidForm.deliveryPeriod || undefined,
            warranty_period: this.addBidForm.warrantyPeriod,
            bid_date: this.addBidForm.bidDate || todayIso()
          }
          if (useExisting) {
            payload.manufacturer_id = this.addBidForm.manufacturerId
          } else {
            payload.company_name = this.addBidForm.companyName
            if (this.addBidForm.unifiedSocialCreditCode) {
              payload.unified_social_credit_code = this.addBidForm.unifiedSocialCreditCode
            }
          }
          await bidApi.createBid(payload)
          this.$message.success('投标单位档案录入成功')
          this.addBidVisible = false
          await this.loadBids()
        } catch (e) {
          const msg = (e.response && e.response.data && e.response.data.message) || e.message || '录入投标单位失败'
          this.$message.error(msg)
        } finally {
          this.creatingBid = false
        }
      })
    },

    openExpertRoomPage() {
      if (!this.selectedTenderId) return
      this.$router.push(`/projects/${this.selectedTenderId}/expert-room`)
    }
  }
}
</script>

<style scoped>
.workbench-page {
  min-height: calc(100vh - 48px);
  background: #F5F7FA;
  display: flex;
  flex-direction: column;
}

.num-tabular {
  font-variant-numeric: tabular-nums;
}

/* ── 空态与错误卡片 ── */
.wb-loading-wrap,
.wb-state-wrap {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px 20px;
}

.wb-state-card {
  width: 100%;
  max-width: 520px;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 6px;
  padding: 44px 28px;
  text-align: center;
  color: #4E5969;
}

.wb-state-card.is-error {
  border-top: 3px solid #F53F3F;
}

.state-icon {
  font-size: 44px;
  color: #86909C;
  margin-bottom: 12px;
}

.wb-state-card.is-error .state-icon {
  color: #F53F3F;
}

.wb-state-card h3 {
  margin: 0 0 8px;
  font-size: 17px;
  color: #1D2129;
}

.wb-state-card p {
  margin: 0 0 20px;
  font-size: 13px;
  line-height: 1.6;
}

.state-actions {
  display: flex;
  justify-content: center;
  gap: 10px;
}

/* ── 顶部标段上下文栏 ── */
.wb-context-bar {
  background: #FFFFFF;
  border-bottom: 1px solid #E5E6EB;
  padding: 12px 24px;
}

.context-top-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}

.context-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  min-width: 0;
  flex: 1;
}

.wb-breadcrumb {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.crumb-link {
  color: #4E5969;
  text-decoration: none;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.crumb-link:hover {
  color: #165DFF;
}

.crumb-sep {
  color: #C9CDD4;
}

.tender-switcher-select {
  width: 300px;
  max-width: 100%;
}

.context-title-tags {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.tender-no-badge {
  font-family: var(--font-sans);
  font-variant-numeric: tabular-nums;
  font-size: 12px;
  font-weight: 600;
  color: #165DFF;
  background: #E8F3FF;
  border: 1px solid #B2D4FF;
  padding: 2px 8px;
  border-radius: 3px;
}

.context-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.ctx-secondary-btn {
  color: #4E5969;
  border-color: #E5E6EB;
  background: #FFFFFF;
}

.ctx-secondary-btn:hover {
  color: #165DFF;
  border-color: #165DFF;
  background: #E8F3FF;
}

.context-meta-strip {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid #F2F3F5;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 0;
  font-size: 12.5px;
  color: #4E5969;
}

.context-meta-strip strong {
  color: #1D2129;
  font-weight: 600;
}

.meta-sep {
  margin: 0 10px;
  color: #E5E6EB;
  user-select: none;
}

.warn-num {
  color: #D46B08 !important;
}

.bid-shortage-badge {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 7px;
  font-size: 11px;
  font-weight: 600;
  color: #D46B08;
  background: #FFF7E8;
  border: 1px solid #FFD591;
  border-radius: 3px;
}

/* ── 主体分栏 ── */
.wb-workspace-body {
  flex: 1;
  display: flex;
  min-height: 0;
}

.wb-step-rail {
  width: 192px;
  background: #F7F8FA;
  border-right: 1px solid #E5E6EB;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  padding: 14px 0;
}

.rail-caption {
  padding: 0 16px 10px;
  font-size: 11px;
  font-weight: 600;
  color: #86909C;
  letter-spacing: 0.4px;
}

.rail-steps-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.rail-step-btn {
  width: 100%;
  text-align: left;
  background: transparent;
  border: none;
  border-left: 3px solid transparent;
  padding: 10px 14px;
  cursor: pointer;
  font-family: inherit;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.rail-step-btn:hover {
  background: #EFF1F4;
}

.rail-step-btn.is-active {
  background: #E8F3FF;
  border-left-color: #165DFF;
}

.rail-step-btn.is-locked {
  opacity: 0.6;
  cursor: not-allowed;
}

.rail-step-btn.is-locked:hover {
  background: transparent;
}

.rail-step-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
}

.rail-step-code {
  font-size: 11px;
  font-weight: 700;
  color: #4E5969;
  background: #E5E6EB;
  padding: 1px 6px;
  border-radius: 2px;
}

.rail-step-btn.is-active .rail-step-code {
  background: #165DFF;
  color: #FFFFFF;
}

.rail-lock-icon {
  font-size: 13px;
  color: #86909C;
}

.rail-step-title {
  font-size: 13px;
  font-weight: 600;
  color: #1D2129;
  line-height: 1.4;
  margin-bottom: 3px;
}

.rail-step-btn.is-active .rail-step-title {
  color: #165DFF;
}

.rail-step-sub {
  font-size: 11px;
  color: #86909C;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.rail-step-btn.is-active .rail-step-sub {
  color: #165DFF;
}

.rail-demo-footer {
  margin-top: auto;
  padding: 12px 16px 4px;
}

.demo-unlocked-tag {
  width: 100%;
  text-align: center;
}

.wb-canvas {
  flex: 1;
  min-width: 0;
  padding: 18px 22px;
  overflow-y: auto;
}

.step-panel-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.statutory-warn-alert {
  border: 1px solid #FFD591;
}

.warn-alert-actions {
  margin-top: 8px;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.panel-card {
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 18px 20px;
}

.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.panel-head h3 {
  margin: 0 0 4px;
  font-size: 15px;
  font-weight: 700;
  color: #1D2129;
}

.panel-head p {
  margin: 0;
  font-size: 12px;
  color: #4E5969;
  line-height: 1.5;
}

.panel-actions {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

/* ── 步骤 1 紧凑横向上传条 ── */
.tender-compact-upload {
  margin-bottom: 14px;
}

.tender-compact-upload ::v-deep .el-upload {
  width: 100%;
  display: block;
}

.tender-compact-upload ::v-deep .el-upload-dragger {
  width: 100%;
  height: auto;
  min-height: 52px;
  padding: 10px 16px;
  border-radius: 4px;
  border: 1px dashed #C9CDD4;
  background: #F7F8FA;
  display: flex;
  align-items: center;
}

.tender-compact-upload ::v-deep .el-upload-dragger:hover {
  border-color: #165DFF;
  background: #E8F3FF;
}

.compact-upload-inner {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.compact-upload-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  text-align: left;
}

.compact-upload-icon {
  font-size: 20px;
  color: #165DFF;
  margin: 0 !important;
  line-height: 1 !important;
}

.compact-upload-text {
  font-size: 13px;
  font-weight: 500;
  color: #1D2129;
}

.compact-upload-hint {
  font-size: 12px;
  color: #86909C;
}

.muted-sub {
  font-size: 11px;
  color: #86909C;
}

.danger-link {
  color: #F53F3F;
}

.hidden-file-input {
  display: none;
}

.price-cell-wrap {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.price-value {
  font-weight: 600;
  color: #1D2129;
}

.price-over-budget {
  color: #F53F3F;
}

.over-budget-badge {
  display: inline-block;
  padding: 1px 6px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.4;
  color: #CB2634;
  background-color: #FFF2F0;
  border: 1px solid #FFCCC7;
  border-radius: 3px;
  cursor: help;
  white-space: nowrap;
}

.gov-link-btn {
  color: #165DFF;
  font-weight: 500;
}

.gov-link-btn:hover,
.gov-link-btn:focus {
  color: #0E42D2;
}

.file-bind-cell {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.bind-info {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.bind-filename {
  font-size: 12px;
  color: #1D2129;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 130px;
}

/* ── 步骤 3: 折叠批量条 + 主从分栏 ── */
.batch-compact-card {
  padding: 12px 16px;
}

.batch-single-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.batch-row-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  flex: 1;
  min-width: 0;
}

.batch-title {
  font-size: 14px;
  font-weight: 700;
  color: #1D2129;
}

.batch-counts {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  font-weight: 600;
  color: #4E5969;
}

.batch-slim-progress {
  width: 150px;
}

.batch-idle-hint {
  font-size: 12px;
  color: #86909C;
}

.batch-row-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.batch-details-drawer {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid #E5E6EB;
}

.batch-collusion-strip {
  font-size: 12px;
  color: #4E5969;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  padding: 6px 10px;
  border-radius: 4px;
  margin-bottom: 10px;
}

.step3-master-detail {
  display: flex;
  align-items: flex-start;
  gap: 14px;
}

.md-bidder-list-panel {
  width: 264px;
  flex-shrink: 0;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.md-panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 14px;
  background: #F7F8FA;
  border-bottom: 1px solid #E5E6EB;
}

.md-panel-title {
  font-size: 13px;
  font-weight: 700;
  color: #1D2129;
}

.md-filter-controls {
  padding: 10px 12px;
  border-bottom: 1px solid #E5E6EB;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.md-status-pills {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 4px;
}

.status-pill-btn {
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 3px;
  padding: 4px 2px;
  font-size: 11px;
  color: #4E5969;
  cursor: pointer;
  font-family: inherit;
  transition: all 0.15s ease;
}

.status-pill-btn:hover {
  border-color: #165DFF;
  color: #165DFF;
}

.status-pill-btn.is-active {
  background: #E8F3FF;
  border-color: #165DFF;
  color: #165DFF;
  font-weight: 600;
}

.md-bidder-items {
  max-height: 680px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
}

.md-empty-filter {
  padding: 28px 12px;
  text-align: center;
  font-size: 12px;
  color: #86909C;
}

.md-bidder-item {
  width: 100%;
  text-align: left;
  background: #FFFFFF;
  border: none;
  border-left: 3px solid transparent;
  border-bottom: 1px solid #F2F3F5;
  padding: 11px 12px;
  cursor: pointer;
  font-family: inherit;
  display: flex;
  flex-direction: column;
  gap: 6px;
  transition: background-color 0.15s ease, border-left-color 0.15s ease;
}

.md-bidder-item:hover {
  background: #F7F8FA;
}

.md-bidder-item.is-selected {
  background: #E8F3FF;
  border-left-color: #165DFF;
}

.md-bidder-name {
  font-size: 13px;
  font-weight: 600;
  color: #1D2129;
  line-height: 1.4;
  word-break: break-word;
}

.md-bidder-item.is-selected .md-bidder-name {
  color: #165DFF;
}

.md-bidder-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}

.md-bidder-counts {
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.md-detail-canvas {
  flex: 1;
  min-width: 0;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 16px 18px;
}

.md-detail-topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  margin-bottom: 14px;
  border-bottom: 1px solid #E5E6EB;
}

.md-detail-title-group {
  display: flex;
  align-items: center;
  gap: 10px;
}

.md-active-name {
  font-size: 15px;
  font-weight: 700;
  color: #1D2129;
}

.md-detail-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.stat-dot {
  color: #C9CDD4;
  margin: 0 2px;
}

.c-pass { color: #00B42A; }
.c-fail { color: #F53F3F; }
.c-rev { color: #FF7D00; }
.c-brand { color: #165DFF; }

.empty-inline-tip {
  padding: 20px;
  text-align: center;
  color: #4E5969;
  font-size: 13px;
  background: #F7F8FA;
  border: 1px dashed #C9CDD4;
  border-radius: 4px;
}

/* ── 步骤 4: 评标提示 ── */
.step4-statutory-alert {
  margin-bottom: 12px;
  border: 1px solid #B2D4FF;
}

.eval-quick-strip {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
  margin-bottom: 14px;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  font-size: 12.5px;
  color: #1D2129;
  flex-wrap: wrap;
}

.eval-hint i {
  margin-right: 4px;
  color: #165DFF;
}

/* ── 步骤 5: 权威定稿横幅 + 核验清单 ── */
.finalization-banner {
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 16px 20px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}

.finalization-banner.is-ready {
  background: #F6FFED;
  border-color: #B7EB8F;
  border-left: 4px solid #00B42A;
}

.finalization-banner.is-draft {
  background: #FFFBE6;
  border-color: #FFE58F;
  border-left: 4px solid #FF7D00;
}

.finalization-banner.is-pending {
  background: #E8F3FF;
  border-color: #B2D4FF;
  border-left: 4px solid #165DFF;
}

.banner-content {
  flex: 1;
  min-width: 260px;
}

.banner-badge-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.banner-icon {
  font-size: 18px;
}

.finalization-banner.is-ready .banner-icon { color: #00B42A; }
.finalization-banner.is-draft .banner-icon { color: #FF7D00; }
.finalization-banner.is-pending .banner-icon { color: #165DFF; }

.banner-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: #1D2129;
}

.banner-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  font-size: 13px;
  color: #4E5969;
}

.banner-meta strong {
  color: #1D2129;
}

.banner-desc {
  margin: 0;
  font-size: 13px;
  color: #4E5969;
  line-height: 1.5;
}

.banner-cta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.archive-checklist-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px;
}

.archive-check-card {
  border: 1px solid #E5E6EB;
  border-left-width: 4px;
  border-radius: 4px;
  padding: 14px 16px;
  background: #FFFFFF;
}

.archive-check-card.chk-ok {
  border-left-color: #00B42A;
}

.archive-check-card.chk-warn {
  border-left-color: #FF7D00;
  background: #FFFDF7;
}

.archive-check-card.chk-pending {
  border-left-color: #86909C;
  background: #F7F8FA;
}

.chk-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.chk-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
}

.chk-step-tag {
  font-size: 11px;
  font-weight: 700;
  color: #165DFF;
  background: #E8F3FF;
  border: 1px solid #B2D4FF;
  padding: 1px 6px;
  border-radius: 2px;
}

.chk-title {
  font-size: 14px;
  color: #1D2129;
}

.chk-detail {
  margin: 0 0 8px;
  font-size: 12.5px;
  color: #4E5969;
  line-height: 1.55;
}

.chk-foot {
  text-align: right;
  border-top: 1px solid #F2F3F5;
  padding-top: 6px;
}

.archive-summary-box {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.archive-kpi-row {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
}

.archive-kpi {
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.kpi-lbl {
  font-size: 12px;
  color: #4E5969;
}

.kpi-val {
  font-size: 16px;
  font-weight: 700;
  color: #1D2129;
}

.archive-export-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 16px;
  background: #E8F3FF;
  border: 1px solid #B2D4FF;
  border-radius: 4px;
}

.export-tip {
  font-size: 12.5px;
  color: #165DFF;
}

.bidder-mode-switch {
  display: inline-flex;
}

@media (max-width: 1120px) {
  .archive-checklist-grid,
  .archive-kpi-row {
    grid-template-columns: 1fr;
  }
  .step3-master-detail {
    flex-direction: column;
  }
  .md-bidder-list-panel {
    width: 100%;
  }
}

@media (max-width: 900px) {
  .wb-workspace-body {
    flex-direction: column;
  }
  .wb-step-rail {
    width: 100%;
    border-right: none;
    border-bottom: 1px solid #E5E6EB;
  }
  .rail-steps-list {
    flex-direction: row;
    overflow-x: auto;
    padding: 0 12px;
  }
  .rail-step-btn {
    min-width: 165px;
    border-left: none;
    border-bottom: 3px solid transparent;
  }
  .rail-step-btn.is-active {
    border-left-color: transparent;
    border-bottom-color: #165DFF;
  }
}
</style>
