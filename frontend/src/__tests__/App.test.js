import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { editor } from 'monaco-editor/esm/vs/editor/editor.main.js'
import App from '../App.vue'

vi.mock('monaco-editor/esm/vs/editor/editor.main.js', () => ({
  editor: {
    create: vi.fn(() => ({ dispose: vi.fn(), setScrollTop: vi.fn() })),
    createModel: vi.fn(() => ({ dispose: vi.fn(), setValue: vi.fn() })),
    setModelLanguage: vi.fn()
  }
}))

const encode = text => Buffer.from(text).toString('base64')
const html = '<html lang="zh-CN"><body>游戏开始🎮<script src="game.js"></script></body></html>'
const js = 'const player = "玩家🦊"'
const files = { 'index.html': encode(html), 'game.js': encode(js) }
const progress = { type: 'progress', message: '正在生成游戏', length: 50 }
const file = { type: 'file', name: 'index.html', content: files['index.html'] }
const complete = { type: 'complete', files, fileCount: 2, message: '游戏生成完成' }
const frame = event => new TextEncoder().encode('data: ' + JSON.stringify(event) + '\r\n\r\n')

function streamResponse(...events) {
  return {
    ok: true,
    body: new ReadableStream({
      start(controller) {
        for (const event of events) controller.enqueue(frame(event))
        controller.close()
      }
    })
  }
}

let wrapper
let fetchMock

beforeEach(async () => {
  vi.clearAllMocks()
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  wrapper = mount(App)
  await wrapper.get('textarea').setValue('  迷宫游戏  ')
})

afterEach(() => {
  wrapper.unmount()
  vi.unstubAllGlobals()
})

async function generate() {
  await wrapper.get('.generate-btn').trigger('click')
  await flushPromises()
}

describe('generation protocol and preview', () => {
  it('renders only after complete, with isolated srcdoc and inline game files', async () => {
    let source
    const body = new ReadableStream({ start(controller) { source = controller } })
    fetchMock.mockResolvedValue({ ok: true, body })
    source.enqueue(frame(progress))
    source.enqueue(frame(file))
    await generate()
    const [url, options] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/generate/stream')
    expect(options.method).toBe('POST')
    expect(options.headers['Content-Type']).toBe('application/json')
    expect(JSON.parse(options.body)).toEqual({ prompt: '迷宫游戏', stream: true })
    expect(options.signal.aborted).toBe(false)
    expect(wrapper.get('.logs').text()).toContain(progress.message)
    expect(wrapper.get('.logs').text()).toContain('index.html')
    expect(wrapper.find('.result-section').exists()).toBe(false)

    source.enqueue(frame({ type: 'file', name: 'game.js', content: files['game.js'] }))
    source.enqueue(frame(complete))
    await flushPromises()
    const iframe = wrapper.get('iframe')
    expect(iframe.attributes('sandbox')).toBe('allow-scripts')
    expect(iframe.attributes('sandbox')).not.toContain('allow-same-origin')
    expect(iframe.attributes('referrerpolicy')).toBe('no-referrer')
    expect(iframe.attributes('srcdoc')).toContain('游戏开始🎮')
    expect(iframe.attributes('srcdoc')).toContain(`<script>${js}</script>`)
    expect(iframe.attributes('srcdoc')).toContain("connect-src 'none'")
    expect(wrapper.find('.stop-btn').exists()).toBe(false)
    expect(body.locked).toBe(false)
  })

  it('uses the final manifest, with a fallback for count-only completion', async () => {
    fetchMock.mockResolvedValueOnce(streamResponse(file, {
      type: 'complete', files: { 'new.htm': encode('<p>最终结果</p>') }, fileCount: 1
    }))
    await generate()
    expect(wrapper.get('iframe').attributes('srcdoc')).toContain('最终结果')
    fetchMock.mockResolvedValueOnce(streamResponse(
      { type: 'file', name: 'index.html', content: encode('旧协议') },
      { type: 'complete', fileCount: 1 }
    ))
    await generate()
    expect(wrapper.get('iframe').attributes('srcdoc')).toContain('旧协议')
  })

  it('posts JSON for non-streaming generation and clears results', async () => {
    await wrapper.get('input[type=checkbox]').setValue(false)
    fetchMock.mockResolvedValue({ ok: true, json: async () => ({ files, message: '完成' }) })
    await generate()
    expect(fetchMock).toHaveBeenCalledWith('/api/generate', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ prompt: '迷宫游戏', stream: false })
    }))
    expect(wrapper.get('iframe').attributes('srcdoc')).toContain('游戏开始🎮')
    await wrapper.get('.clear-btn').trigger('click')
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.find('.logs').exists()).toBe(false)
  })

  it.each([
    [() => streamResponse(file, { type: 'error', message: '未通过安全检查', code: 400 }), '安全检查'],
    [() => streamResponse(file), '提前中断'],
    [() => streamResponse({ ...file, name: '../index.html' }, complete), '文件名'],
    [() => streamResponse({ ...complete, fileCount: 3 }), '数量不符'],
    [() => streamResponse({ type: 'complete', files: { 'a.html': '???' } }), 'Base64'],
    [() => streamResponse({ type: 'complete', files: { '/a.html': encode('foo') } }), '文件名'],
    [() => ({ ok: false, status: 503, json: async () => ({ detail: '生成服务尚未配置' }) }), '尚未配置'],
    [() => ({ ok: false, status: 502, json: async () => JSON.parse('<html>') }), 'HTTP 502'],
    [() => { throw new TypeError('Failed to fetch') }, '网络请求失败']
  ])('discards incomplete or rejected files (%s, %s)', async (response, message) => {
    fetchMock.mockImplementation(response)
    await generate()
    expect(wrapper.get('.error-message').text()).toContain(message)
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.find('.download-btn').exists()).toBe(false)
    expect(wrapper.get('.generate-btn').element.disabled).toBe(false)
  })
})

describe('cancellation and lifecycle', () => {
  it('stops an active stream without showing a failure', async () => {
    const cancel = vi.fn()
    fetchMock.mockResolvedValue({ ok: true, body: new ReadableStream({ cancel }) })
    await generate()
    const signal = fetchMock.mock.calls[0][1].signal
    await wrapper.get('.stop-btn').trigger('click')
    await flushPromises()
    expect(signal.aborted).toBe(true)
    expect(cancel).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('已停止生成')
    expect(wrapper.find('.error-message').exists()).toBe(false)
    expect(wrapper.get('.generate-btn').element.disabled).toBe(false)
  })

  it('aborts the old request and ignores a late sync response', async () => {
    await wrapper.get('input[type=checkbox]').setValue(false)
    let resolveOld
    fetchMock.mockResolvedValueOnce({
      ok: true, json: () => new Promise(resolve => { resolveOld = resolve })
    }).mockResolvedValueOnce({ ok: true, json: async () => ({ files }) })
    await generate()
    const signal = fetchMock.mock.calls[0][1].signal
    await wrapper.vm.generateGame()
    expect(signal.aborted).toBe(true)
    resolveOld({ files: { 'old.html': encode('过期内容') } })
    await flushPromises()
    expect(wrapper.get('iframe').attributes('srcdoc')).toContain('游戏开始🎮')
    expect(wrapper.text()).not.toContain('过期内容')
  })

  it('cancels an outstanding fetch on unmount', async () => {
    fetchMock.mockImplementation(() => new Promise(() => {}))
    await generate()
    wrapper.unmount()
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true)
  })

  it('shows source as literal text if Monaco cannot start', async () => {
    editor.create.mockImplementationOnce(() => { throw new Error('unavailable') })
    fetchMock.mockResolvedValue(streamResponse(complete))
    await generate()
    await wrapper.get('.code-tab').trigger('click')
    await vi.dynamicImportSettled()
    expect(wrapper.get('pre').text()).toBe(html)
    expect(wrapper.find('pre script').exists()).toBe(false)
    expect(editor.createModel.mock.results[0].value.dispose).toHaveBeenCalledOnce()
  })

  it('ignores an old failure while the replacement request is still running', async () => {
    let rejectOld
    fetchMock.mockImplementationOnce(() => new Promise((_, reject) => { rejectOld = reject }))
      .mockImplementationOnce(() => new Promise(() => {}))
    await generate()
    wrapper.vm.generateGame()
    rejectOld(new Error('过期错误'))
    await flushPromises()
    expect(wrapper.find('.error-message').exists()).toBe(false)
    expect(wrapper.get('.stop-btn').text()).toBe('停止生成')
  })

  it('creates Monaco on demand, reuses the model and disposes both on exit and unmount', async () => {
    fetchMock.mockResolvedValue(streamResponse(complete))
    await generate()
    expect(editor.create).not.toHaveBeenCalled()
    await wrapper.get('.code-tab').trigger('click')
    await vi.dynamicImportSettled()
    expect(editor.create).toHaveBeenCalledOnce()
    expect(editor.createModel).toHaveBeenCalledWith(html, 'html')
    const instance = editor.create.mock.results[0].value
    const model = editor.createModel.mock.results[0].value
    await wrapper.findAll('.code-section .file-tab')[1].trigger('click')
    expect(editor.createModel).toHaveBeenCalledOnce()
    expect(editor.setModelLanguage).toHaveBeenCalledWith(model, 'javascript')
    expect(model.setValue).toHaveBeenCalledWith(js)

    await wrapper.get('.preview-tab').trigger('click')
    expect(wrapper.find('.monaco-container').exists()).toBe(false)
    expect(instance.dispose).toHaveBeenCalledOnce()
    expect(model.dispose).toHaveBeenCalledOnce()
    await wrapper.get('.code-tab').trigger('click')
    await vi.dynamicImportSettled()
    expect(editor.createModel).toHaveBeenLastCalledWith(js, 'javascript')
    wrapper.unmount()
    expect(editor.create.mock.results[1].value.dispose).toHaveBeenCalledOnce()
    expect(editor.createModel.mock.results[1].value.dispose).toHaveBeenCalledOnce()
  })
})
