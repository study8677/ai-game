<template>
  <div class="app">
    <!-- 标题栏 -->
    <header class="header">
      <div class="container">
        <h1 class="title">🎮 AI Game Generator</h1>
        <p class="subtitle">用自然语言描述，生成可玩的 HTML5 游戏</p>
      </div>
    </header>

    <!-- 主要内容区域 -->
    <main class="main">
      <div class="container">
        <!-- 输入区域 -->
        <div class="input-section">
          <div class="input-group">
            <label for="gamePrompt" class="input-label">
              描述您想要的游戏（{{ gamePrompt.length }}/1000）
            </label>
            <textarea
              id="gamePrompt"
              v-model="gamePrompt"
              class="game-input"
              placeholder="例如：制作一个简单的贪吃蛇游戏，用方向键控制蛇移动，吃到食物会变长，撞墙或撞到自己就失败..."
              rows="4"
              maxlength="1000"
              :disabled="isGenerating"
            ></textarea>
          </div>

          <div class="controls">
            <button
              @click="generateGame"
              class="generate-btn"
              :disabled="!gamePrompt.trim() || isGenerating"
            >
              <span v-if="isGenerating" class="loading-spinner"></span>
              {{ isGenerating ? '生成中...' : '🚀 生成游戏' }}
            </button>

            <button v-if="isGenerating" class="clear-btn stop-btn" @click="stopGeneration">
              停止生成
            </button>

            <div class="options">
              <label class="checkbox-label">
                <input type="checkbox" v-model="streamMode" :disabled="isGenerating">
                <span class="checkmark"></span>
                实时流式生成
              </label>
            </div>
          </div>
        </div>

        <!-- 进度显示 -->
        <div v-if="isGenerating || generationLogs.length > 0" class="progress-section">
          <div class="progress-header">
            <h3>生成进度</h3>
            <div v-if="isGenerating" class="progress-bar">
              <div class="progress-fill" :style="{ width: progressPercent + '%' }"></div>
            </div>
          </div>

          <div ref="logsContainer" class="logs">
            <div
              v-for="(log, index) in generationLogs"
              :key="index"
              class="log-item"
              :class="log.type"
            >
              <span class="log-time">{{ log.time.toLocaleTimeString() }}</span>
              <span class="log-message">{{ log.message }}</span>
            </div>
          </div>
        </div>

        <!-- 结果显示区域 -->
        <div v-if="previewHtml" class="result-section">
          <div class="result-header">
            <h3>🎉 游戏生成完成！</h3>
            <div class="result-actions">
              <button @click="downloadGame" class="download-btn">
                📦 下载游戏文件
              </button>
              <button @click="clearResult" class="clear-btn">
                🗑️ 清除结果
              </button>
            </div>
          </div>

          <div class="file-tabs">
            <button class="file-tab preview-tab" :class="{ active: !showCode }" @click="showCode = false">
              游戏预览
            </button>
            <button class="file-tab code-tab" :class="{ active: showCode }" @click="showCode = true">
              查看代码
            </button>
          </div>
          <div v-if="!showCode" class="game-frame">
            <iframe
              sandbox="allow-scripts"
              referrerpolicy="no-referrer"
              :srcdoc="previewHtml"
              class="game-iframe"
              title="游戏预览"
            ></iframe>
          </div>
          <div v-else class="code-section">
            <div class="file-tabs">
              <button
                v-for="name in Object.keys(gameFiles)"
                :key="name"
                @click="activeFile = name"
                class="file-tab"
                :class="{ active: activeFile === name }"
              >
                {{ name }}
              </button>
            </div>
            <CodeViewer :filename="activeFile" :content="gameFiles[activeFile]" />
          </div>
        </div>

        <!-- 错误显示 -->
        <div v-if="errorMessage" class="error-section">
          <div class="error-message">
            <span class="error-icon">❌</span>
            <span>{{ errorMessage }}</span>
            <button @click="errorMessage = ''" class="error-close">×</button>
          </div>
        </div>
      </div>
    </main>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, shallowRef } from 'vue'
import JSZip from 'jszip'
import CodeViewer from './CodeViewer.vue'
import {
  MAX_FILES, buildGameZip, buildSafePreviewHtml, decodeGameFiles, htmlEntry, readSseEvents, sanitizeFilename
} from './utils/gameUtils.js'

const gamePrompt = ref('')
const streamMode = ref(true)
const currentRequest = shallowRef(null)
const isGenerating = computed(() => currentRequest.value !== null)
const gameFiles = shallowRef({})
const activeFile = ref('')
const previewHtml = ref('')
const showCode = ref(false)
const generationLogs = ref([])
const logsContainer = ref(null)
const progressPercent = ref(0)
const errorMessage = ref('')

function addLog(message, type = 'info') {
  generationLogs.value.push({ time: new Date(), message, type })
  if (generationLogs.value.length > 100) generationLogs.value.shift()
  nextTick(() => {
    const logs = logsContainer.value
    if (logs) logs.scrollTop = logs.scrollHeight
  })
}

function abortRequest() {
  currentRequest.value?.abort()
  currentRequest.value = null
}

onBeforeUnmount(abortRequest)

function clearResult() {
  abortRequest()
  gameFiles.value = {}
  activeFile.value = ''
  previewHtml.value = ''
  showCode.value = false
  generationLogs.value = []
  progressPercent.value = 0
  errorMessage.value = ''
}

function stopGeneration() {
  abortRequest()
  progressPercent.value = 0
  addLog('已停止生成', 'warning')
}

async function receiveStream(body, signal) {
  const pending = new Map()
  for await (const event of readSseEvents(body, signal)) {
    if (signal.aborted) return
    switch (event.type) {
      case 'progress':
        progressPercent.value = Math.min((event.length || 0) / 50, 90)
        addLog(event.message)
        break
      case 'file':
        if (!sanitizeFilename(event.name) || pending.has(event.name) || pending.size >= MAX_FILES) {
          throw new Error('游戏文件名无效或重复')
        }
        pending.set(event.name, event.content)
        addLog(`收到文件 ${event.name}`)
        break
      case 'complete': {
        // Phase 1 sends the checked manifest. Older streams only sent fileCount.
        const files = event.files === undefined ? Object.fromEntries(pending) : event.files
        if (event.fileCount !== undefined && event.fileCount !== Object.keys(files || {}).length) {
          throw new Error('收到的游戏文件数量不符')
        }
        return { files, message: event.message }
      }
      case 'error':
        throw new Error(event.message || '生成服务返回错误')
    }
  }
  if (!signal.aborted) throw new Error('生成连接提前中断，请重试')
}

async function generateGame() {
  const prompt = gamePrompt.value.trim()
  if (!prompt) return
  clearResult()
  const request = new AbortController()
  currentRequest.value = request
  const stream = streamMode.value
  addLog('开始生成游戏…')
  try {
    const base = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')
    const response = await fetch(base + (stream ? '/api/generate/stream' : '/api/generate'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt, stream }),
      signal: request.signal
    })
    if (request.signal.aborted) return
    if (!response.ok) {
      const error = await response.json().catch(() => null)
      throw new Error(error?.detail || `请求失败 (HTTP ${response.status})`)
    }
    const result = stream
      ? await receiveStream(response.body, request.signal)
      : await response.json().catch(() => { throw new Error('生成服务返回的 JSON 无效') })
    if (currentRequest.value !== request) return
    const files = decodeGameFiles(result?.files)
    const html = buildSafePreviewHtml(files)
    gameFiles.value = files
    activeFile.value = htmlEntry(files)
    previewHtml.value = html
    progressPercent.value = 100
    addLog(result.message || '游戏生成完成', 'success')
  } catch (error) {
    if (currentRequest.value !== request) return
    errorMessage.value = error instanceof TypeError ? '网络请求失败，请检查连接后重试' : error.message
    addLog(errorMessage.value, 'error')
  } finally {
    if (currentRequest.value === request) currentRequest.value = null
  }
}

async function downloadGame() {
  const files = gameFiles.value
  try {
    const blob = await buildGameZip(files, JSZip)
    if (files !== gameFiles.value) return
    const url = URL.createObjectURL(blob)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = 'ai-generated-game.zip'
      link.click()
      addLog('已开始下载游戏文件', 'success')
    } finally {
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    }
  } catch {
    if (files === gameFiles.value) errorMessage.value = '游戏文件下载失败，请重试'
  }
}
</script>

<style scoped>
.app {
  min-height: 100vh;
  color: white;
}

.header {
  background: rgba(255, 255, 255, 0.1);
  backdrop-filter: blur(10px);
  padding: 2rem 0;
  text-align: center;
  border-bottom: 1px solid rgba(255, 255, 255, 0.2);
}

.container {
  max-width: 1200px;
  margin: 0 auto;
  padding: 0 1rem;
}

.title {
  font-size: 2.5rem;
  font-weight: 700;
  margin-bottom: 0.5rem;
  background: linear-gradient(45deg, #fff, #a8edea);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}

.subtitle {
  font-size: 1.1rem;
  opacity: 0.9;
}

.main {
  padding: 2rem 0;
}

.input-section {
  background: rgba(255, 255, 255, 0.1);
  backdrop-filter: blur(10px);
  border-radius: 1rem;
  padding: 2rem;
  margin-bottom: 2rem;
  border: 1px solid rgba(255, 255, 255, 0.2);
}

.input-group {
  margin-bottom: 1.5rem;
}

.input-label {
  display: block;
  font-size: 1.1rem;
  font-weight: 600;
  margin-bottom: 0.5rem;
}

.game-input {
  width: 100%;
  padding: 1rem;
  border: 2px solid rgba(255, 255, 255, 0.3);
  border-radius: 0.5rem;
  background: rgba(255, 255, 255, 0.1);
  color: white;
  font-size: 1rem;
  resize: vertical;
  min-height: 100px;
}

.game-input::placeholder {
  color: rgba(255, 255, 255, 0.7);
}

.game-input:focus {
  outline: none;
  border-color: #a8edea;
  box-shadow: 0 0 0 3px rgba(168, 237, 234, 0.3);
}

.controls {
  display: flex;
  align-items: center;
  gap: 1rem;
  flex-wrap: wrap;
}

.generate-btn {
  background: linear-gradient(45deg, #667eea, #764ba2);
  color: white;
  border: none;
  padding: 1rem 2rem;
  border-radius: 0.5rem;
  font-size: 1.1rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.3s ease;
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.generate-btn:hover:not(:disabled) {
  transform: translateY(-2px);
  box-shadow: 0 5px 15px rgba(0, 0, 0, 0.3);
}

.generate-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
  transform: none;
}

.loading-spinner {
  width: 1rem;
  height: 1rem;
  border: 2px solid transparent;
  border-top: 2px solid currentColor;
  border-radius: 50%;
  animation: spin 1s linear infinite;
}

@keyframes spin {
  0% { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}

.checkbox-label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  cursor: pointer;
  font-size: 0.9rem;
}

.checkbox-label input {
  margin: 0;
}

.progress-section,
.result-section,
.error-section {
  background: rgba(255, 255, 255, 0.1);
  backdrop-filter: blur(10px);
  border-radius: 1rem;
  padding: 2rem;
  margin-bottom: 2rem;
  border: 1px solid rgba(255, 255, 255, 0.2);
}

.progress-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 1rem;
}

.progress-bar {
  width: 200px;
  height: 6px;
  background: rgba(255, 255, 255, 0.3);
  border-radius: 3px;
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: linear-gradient(90deg, #667eea, #764ba2);
  transition: width 0.3s ease;
}

.logs {
  max-height: 200px;
  overflow-y: auto;
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 0.5rem;
  padding: 1rem;
  background: rgba(0, 0, 0, 0.2);
}

.log-item {
  display: flex;
  gap: 1rem;
  margin-bottom: 0.5rem;
  font-size: 0.9rem;
}

.log-time {
  color: rgba(255, 255, 255, 0.7);
  font-family: monospace;
  white-space: nowrap;
}

.log-item.error .log-message {
  color: #ff6b6b;
}

.log-item.success .log-message {
  color: #51cf66;
}

.log-item.warning .log-message {
  color: #ffd43b;
}

.result-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 2rem;
  flex-wrap: wrap;
  gap: 1rem;
}

.result-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 1rem;
}

.download-btn,
.clear-btn {
  padding: 0.75rem 1.5rem;
  border: none;
  border-radius: 0.5rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.3s ease;
}

.download-btn {
  background: linear-gradient(45deg, #51cf66, #37b24d);
  color: white;
}

.clear-btn {
  background: rgba(255, 255, 255, 0.2);
  color: white;
  border: 1px solid rgba(255, 255, 255, 0.3);
}

.download-btn:hover,
.clear-btn:hover {
  transform: translateY(-2px);
  box-shadow: 0 5px 15px rgba(0, 0, 0, 0.3);
}

.game-frame {
  border: 2px solid rgba(255, 255, 255, 0.3);
  border-radius: 0.5rem;
  overflow: hidden;
  background: white;
}

.game-iframe {
  border: 0;
  width: 100%;
  height: 400px;
  display: block;
}

.file-tabs {
  display: flex;
  gap: 0.5rem;
  margin-bottom: 1rem;
  flex-wrap: wrap;
}

.file-tab {
  overflow-wrap: anywhere;
  padding: 0.5rem 1rem;
  border: 1px solid rgba(255, 255, 255, 0.3);
  border-radius: 0.25rem;
  background: rgba(255, 255, 255, 0.1);
  color: white;
  cursor: pointer;
  transition: all 0.3s ease;
  font-size: 0.9rem;
}

.file-tab:hover {
  background: rgba(255, 255, 255, 0.2);
}

.file-tab.active {
  background: linear-gradient(45deg, #667eea, #764ba2);
  border-color: transparent;
}

.monaco-container {
  height: 400px;
  border: 2px solid rgba(255, 255, 255, 0.3);
  border-radius: 0.5rem;
  overflow: hidden;
}

.error-message {
  display: flex;
  align-items: center;
  gap: 1rem;
  padding: 1rem;
  background: rgba(255, 107, 107, 0.2);
  border: 1px solid rgba(255, 107, 107, 0.5);
  border-radius: 0.5rem;
  color: #ff6b6b;
}

.error-close {
  background: none;
  border: none;
  color: #ff6b6b;
  font-size: 1.5rem;
  cursor: pointer;
  margin-left: auto;
}
</style>
