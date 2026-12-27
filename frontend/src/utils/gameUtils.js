// File limits are shared with backend/ai_engine.py.
export const MAX_FILES = 10
const MAX_FILE_BYTES = 256 * 1024
const MAX_TOTAL_BYTES = 1024 * 1024

export function decodeBase64Utf8(base64Str) {
  if (typeof base64Str !== 'string') throw new Error('无效的 Base64 文件内容')
  const encoded = base64Str.replace(/\s/g, '')
  try {
    const binary = atob(encoded)
    // Some decoders accept misplaced padding or discard invalid characters.
    if (btoa(binary) !== encoded) throw new Error()
    const bytes = Uint8Array.from(binary, char => char.charCodeAt(0))
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    throw new Error('文件不是有效的 UTF-8 Base64 数据')
  }
}

// Keep in sync with backend/guard.py. Never repair paths by taking their basename.
export function sanitizeFilename(name) {
  if (typeof name !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(name)
      || name.includes('..') || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])\./i.test(name)
      || !/\.(html?|css|js)$/i.test(name)) return null
  return name
}

export function decodeGameFiles(files) {
  if (!files || typeof files !== 'object' || Array.isArray(files)) throw new Error('文件清单无效')
  const entries = Object.entries(files)
  if (!entries.length || entries.length > MAX_FILES) throw new Error('游戏文件数量无效')
  const names = new Set()
  const decoded = {}
  let total = 0
  for (const [name, content] of entries) {
    if (!sanitizeFilename(name) || names.has(name.toLowerCase())) throw new Error('游戏文件名无效或重复')
    names.add(name.toLowerCase())
    const text = decodeBase64Utf8(content)
    const size = new TextEncoder().encode(text).length
    total += size
    if (!text.trim() || size > MAX_FILE_BYTES || total > MAX_TOTAL_BYTES) {
      throw new Error('游戏文件为空或过大')
    }
    decoded[name] = text
  }
  return decoded
}

export function htmlEntry(files) {
  const names = Object.keys(files).filter(name => sanitizeFilename(name) && /\.html?$/i.test(name))
  return names.find(name => /^index\.html?$/i.test(name)) || names[0]
}

const CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; frame-src 'none'; object-src 'none'; base-uri 'none';"

function localAsset(files, path, suffix) {
  const name = sanitizeFilename(path?.replace(/^\.\//, ''))
  if (!name || !name.toLowerCase().endsWith(suffix) || !Object.hasOwn(files, name)) {
    throw new Error('预览只能引用游戏内的 CSS 和 JS 文件')
  }
  return files[name]
}

export function buildSafePreviewHtml(gameFiles) {
  const source = gameFiles[htmlEntry(gameFiles)]
  if (!source?.trim()) throw new Error('缺少可预览的 HTML 文件')

  // Parse in a template's inert document. Never load resources in the host page.
  // Fragment parsing discards <html> itself, so capture its attributes separately.
  const template = document.createElement('template')
  const doc = template.content.ownerDocument
  const root = doc.createElement('html')
  const markup = source.replace(/^(?:\s|<!--[\s\S]*?-->|<!doctype\s+html[^>]*>)*/i, '')
  const opening = markup.match(/^<html(?=[\s>])((?:[^"'>]|"[^"]*"|'[^']*')*)>/i)
  if (opening) {
    template.innerHTML = '<div' + opening[1] + '></div>'
    for (const { name, value } of template.content.firstElementChild.attributes) {
      if (!/^on|^manifest$/i.test(name)) root.setAttribute(name, value)
    }
  }
  root.innerHTML = markup.slice(opening?.[0].length || 0)
  for (const node of root.querySelectorAll('base, meta[http-equiv], iframe, frame, object, embed')) {
    node.remove()
  }
  for (const link of root.querySelectorAll('link')) {
    if (link.getAttribute('rel')?.toLowerCase() !== 'stylesheet') {
      link.remove()
      continue
    }
    const css = localAsset(gameFiles, link.getAttribute('href'), '.css')
    const style = doc.createElement('style')
    if (link.hasAttribute('media')) style.setAttribute('media', link.getAttribute('media'))
    style.textContent = css.replace(/<\/style/gi, match => '<\\/' + match.slice(2))
    link.replaceWith(style)
  }
  for (const script of root.querySelectorAll('script[src]')) {
    const js = localAsset(gameFiles, script.getAttribute('src'), '.js')
    script.removeAttribute('src')
    script.textContent = js.replace(/<\/script/gi, match => '<\\/' + match.slice(2))
    // Inline classic scripts ignore defer. Keep DOM-dependent code after the body content.
    if (script.hasAttribute('defer')) root.querySelector('body')?.append(script)
  }
  const head = root.firstElementChild?.localName === 'head' ? root.firstElementChild : doc.createElement('head')
  if (!head.parentNode) root.prepend(head)
  const policy = doc.createElement('meta')
  policy.setAttribute('http-equiv', 'Content-Security-Policy')
  policy.setAttribute('content', CSP)
  head.prepend(policy)
  return '<!DOCTYPE html>\n' + root.outerHTML
}

// Decode UTF-8 across reads and frame SSE on blank lines, independent of TCP chunk boundaries.
export async function* readSseEvents(body, signal) {
  if (!body) throw new Error('生成服务未返回数据流')
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  const cancel = () => reader.cancel().catch(() => {})
  signal?.addEventListener('abort', cancel, { once: true })
  let partialLine = ''
  let trailingCR = false
  let data = []
  try {
    while (!signal?.aborted) {
      const { done, value } = await reader.read()
      if (signal?.aborted) return
      let chunk = decoder.decode(value, { stream: !done })
      if (!done && !chunk) continue
      if (trailingCR && chunk.startsWith('\n')) chunk = chunk.slice(1)
      trailingCR = chunk.endsWith('\r')
      if (done) chunk += '\n\n'
      // Split only new text: a Base64 manifest may span many small reads.
      const lines = chunk.split(/\r\n|\r|\n/)
      lines[0] = partialLine + lines[0]
      partialLine = lines.pop()
      for (const line of lines) {
        if (line.startsWith('data:') || line === 'data') {
          data.push(line.slice(5).replace(/^ /, ''))
        } else if (!line && data.length) {
          let event
          try {
            event = JSON.parse(data.join('\n'))
          } catch {
            throw new Error('生成事件 JSON 格式无效')
          }
          data = []
          if (!['progress', 'file', 'complete', 'error'].includes(event?.type)) {
            throw new Error('未知的生成事件')
          }
          if (signal?.aborted) return
          yield event
        }
      }
      if (done) return
    }
  } finally {
    signal?.removeEventListener('abort', cancel)
    cancel()
    reader.releaseLock()
  }
}

export async function buildGameZip(gameFiles, JSZipImpl) {
  const zip = new JSZipImpl()
  const names = new Set()
  for (const [name, content] of Object.entries(gameFiles)) {
    if (!sanitizeFilename(name) || names.has(name.toLowerCase())) continue
    names.add(name.toLowerCase())
    zip.file(name, content)
  }
  if (!names.size) throw new Error('没有可打包的游戏文件')
  return zip.generateAsync({ type: 'blob' })
}
