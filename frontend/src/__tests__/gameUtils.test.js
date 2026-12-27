import { describe, expect, it, vi } from 'vitest'
import JSZip from 'jszip'
import {
  buildGameZip, buildSafePreviewHtml, decodeBase64Utf8, decodeGameFiles,
  readSseEvents, sanitizeFilename
} from '../utils/gameUtils.js'

const encode = text => Buffer.from(text).toString('base64')

describe('UTF-8 Base64', () => {
  it('decodes Chinese, emoji and split Base64', () => {
    const text = '游戏开始！🎮 🐉\n得分：42'
    expect(decodeBase64Utf8(encode(text).replace(/.{3}/g, '$& \r\n\t'))).toBe(text)
    expect(decodeBase64Utf8('')).toBe('')
  })

  it.each([null, 123, 'A', 'a?==', 'YW=Jj', 'YWJj=', 'AB==', '/w=='])('rejects %j', value => {
    expect(() => decodeBase64Utf8(value)).toThrow(/Base64/)
  })

  it('rejects invalid manifests without returning partial results', () => {
    const ok = encode('游戏')
    for (const files of [
      null, [], {}, { 'A.js': ok, 'a.js': ok }, { 'a.js': ok, '../b.js': ok },
      { 'x.css': encode(' ') }, { 'x.js': encode('a'.repeat(262145)) },
      Object.fromEntries(Array.from({ length: 11 }, (_, i) => [i + '.js', ok]))
    ]) expect(() => decodeGameFiles(files)).toThrow()
  })
})

describe('flat game filenames', () => {
  it.each(['index.html', 'a.HTM', 'a-v2.1.JS', '3_d.css', 'a'.repeat(61) + '.js'])('allows %s', name => {
    expect(sanitizeFilename(name)).toBe(name)
  })

  it.each([
    '../a.js', 'a..b.js', '/a.html', 'C:\\a.js', 'C:a.css', '\\\\host\\a.js', 'a/b.css',
    'a\0.js', 'a.js\n', '.hidden.html', 'abc%2Ffile.js', 'a.js.exe', 'index.svg', 'a.mjs',
    'README.md', '__proto__', 'CON.html', 'Lpt1.test.js', 'a'.repeat(62) + '.js', null
  ])('rejects %j', name => {
    expect(sanitizeFilename(name)).toBeNull()
  })
})

describe('preview document', () => {
  const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; frame-src 'none'; object-src 'none'; base-uri 'none';"

  it.each(['', '<!doctype html>', '<!DocType HTML>'])('normalizes %s and preserves language', doctype => {
    const html = buildSafePreviewHtml({
      'game.HTM': doctype + '<html lang="zh-CN" dir="ltr"><body>得分🎮<script>let score=0</script></body></html>'
    })
    expect(html.match(/<!doctype/ig)).toHaveLength(1)
    expect(html).toContain('<html lang="zh-CN" dir="ltr"><head><meta http-equiv="Content-Security-Policy"')
    expect(html).toContain(`content="${policy}"`)
    expect(html).toContain('得分🎮<script>let score=0</script>')
  })

  it('puts the policy ahead of supplied head content and removes competing metadata', () => {
    const html = buildSafePreviewHtml({
      'index.html': '<html><head id="a"><meta http-equiv="refresh" content="0"><base href="/"><title>游戏</title></head><body></body></html>'
    })
    expect(html).toContain('<head id="a"><meta http-equiv="Content-Security-Policy"')
    expect(html).toContain('<title>游戏</title>')
    expect(html).not.toMatch(/refresh|<base/i)
  })

  it('inlines local resources, preserving content and escaping raw closing tags', () => {
    const html = buildSafePreviewHtml({
      'other.html': 'wrong entry',
      'index.html': `<html><head><LINK href='./main.css' rel='stylesheet'></head>
        <body><canvas></canvas><script src="game.js"></script></body></html>`,
      'main.css': 'p::after { content: "</STYLE>"; }',
      'game.js': 'const s="</ScRiPt>"; if (2 < 3 && s) play()'
    })
    expect(html).toContain('<style>p::after { content: "<\\/STYLE>"; }</style>')
    expect(html).toContain('<script>const s="<\\/ScRiPt>"; if (2 < 3 && s) play()</script>')
    expect(html).not.toMatch(/<link|src=|wrong entry/i)
  })

  it('places deferred scripts after body elements', () => {
    const html = buildSafePreviewHtml({
      'index.html': '<head><script defer src="./play.js"></script></head><body><canvas></canvas></body>',
      'play.js': 'play()'
    })
    expect(html.indexOf('play()')).toBeGreaterThan(html.indexOf('</canvas>'))
  })

  it('preserves media conditions when inlining local stylesheets', () => {
    const html = buildSafePreviewHtml({
      'index.html': '<link rel="stylesheet" type="text/css" media="print" href="print.css">',
      'print.css': 'canvas { display: none }'
    })
    expect(html).toContain('<style media="print">canvas { display: none }</style>')
  })

  it.each(['', 'https://example.org/a.js', '//example.org/a.js', '../a.js', 'missing.js'])('refuses %s', path => {
    expect(() => buildSafePreviewHtml({
      'index.html': `<script src="${path}"></script>`, 'a.js': 'play()'
    })).toThrow(/引用/)
  })

  it('rejects bundles without HTML', () => {
    expect(() => buildSafePreviewHtml({ 'game.js': 'play()' })).toThrow(/HTML/)
  })
})

describe('SSE framing', () => {
  async function parse(text, split = false) {
    const bytes = new TextEncoder().encode(text)
    const body = new ReadableStream({
      start(controller) {
        if (split) {
          for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
        } else controller.enqueue(bytes)
        controller.close()
      }
    })
    const result = []
    for await (const event of readSseEvents(body)) result.push(event)
    expect(body.locked).toBe(false)
    return result
  }

  it.each([true, false])('handles arbitrary UTF-8 chunks, CRLF, multiline data and EOF (split=%s)', async split => {
    const text = ': ping\r\nid: 1\r\ndata: {"type":"progress",\r\ndata: "message":"生成🎮"}\r\n\r\n' +
      'data:{"type":"file","name":"x.js","content":"YQ=="}\n\n' +
      'data: {"type":"complete","fileCount":1}'
    expect(await parse(text, split)).toEqual([
      { type: 'progress', message: '生成🎮' },
      { type: 'file', name: 'x.js', content: 'YQ==' },
      { type: 'complete', fileCount: 1 }
    ])
  })

  it('parses backend errors and rejects malformed frames', async () => {
    const error = { type: 'error', code: 400, message: '安全检查失败' }
    expect(await parse('data: ' + JSON.stringify(error) + '\n\n')).toEqual([error])
    await expect(parse('data: {')).rejects.toThrow(/JSON/)
    await expect(parse('data: {"type":"other"}')).rejects.toThrow(/未知/)
  })

  it('cancels a pending read and releases the lock', async () => {
    const cancel = vi.fn()
    const body = new ReadableStream({ cancel })
    const controller = new AbortController()
    const pending = readSseEvents(body, controller.signal).next()
    controller.abort()
    expect((await pending).done).toBe(true)
    expect(cancel).toHaveBeenCalledOnce()
    expect(body.locked).toBe(false)
  })
})

describe('ZIP export', () => {
  it('writes only safe flat filenames and preserves UTF-8 in an actual archive', async () => {
    const zip = await buildGameZip({
      'index.html': '中文🎮', 'game.js': 'play()', 'GAME.JS': 'duplicate',
      '../game.js': 'bad', '/tmp.css': 'bad', 'a\\b.js': 'bad', 'readme.md': 'bad'
    }, JSZip)
    const unpacked = await JSZip.loadAsync(await zip.arrayBuffer())
    expect(Object.keys(unpacked.files)).toEqual(['index.html', 'game.js'])
    expect(unpacked.file('game.js').unsafeOriginalName).toBe('game.js')
    expect(await unpacked.file('index.html').async('string')).toBe('中文🎮')
  })

  it('never passes unsafe names to JSZip', async () => {
    const file = vi.fn()
    class Zip {
      file = file
      generateAsync() { return 'archive' }
    }
    await buildGameZip({ 'a.js': 'play()', '../a.js': 'bad', 'bad.exe': 'bad' }, Zip)
    expect(file.mock.calls).toEqual([['a.js', 'play()']])
    await expect(buildGameZip({ '../a.js': 'bad' }, Zip)).rejects.toThrow()
  })
})
