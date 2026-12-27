<template>
  <pre v-if="unavailable" class="plain-source">{{ content }}</pre>
  <div v-else ref="container" class="monaco-container"></div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  filename: { type: String, required: true },
  content: { type: String, required: true }
})
const container = ref(null)
const unavailable = ref(false)
let editor
let model
let monaco

function language() {
  if (/\.css$/i.test(props.filename)) return 'css'
  if (/\.js$/i.test(props.filename)) return 'javascript'
  return 'html'
}

onMounted(async () => {
  try {
    monaco = await import('monaco-editor/esm/vs/editor/editor.main.js')
    if (!container.value) return
    model = monaco.editor.createModel(props.content, language())
    editor = monaco.editor.create(container.value, {
      model,
      theme: 'vs-dark',
      readOnly: true,
      automaticLayout: true,
      wordWrap: 'on',
      links: false,
      minimap: { enabled: false }
    })
  } catch {
    model?.dispose()
    model = null
    unavailable.value = true
  }
})

watch(() => [props.filename, props.content], () => {
  if (!model) return
  monaco.editor.setModelLanguage(model, language())
  model.setValue(props.content)
  editor.setScrollTop(0)
})

onBeforeUnmount(() => {
  editor?.dispose()
  model?.dispose()
})
</script>

<style scoped>
.plain-source {
  max-height: 400px;
  overflow: auto;
  padding: 1rem;
  background: #1e1e1e;
}
</style>
