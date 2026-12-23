import { expect, test } from '@playwright/test'
import { externalUrls } from './external-urls.ts'

const CASES: readonly [file: string, text: string, expected: string[]][] = [
  ['a.html', '<script src="//cdn.example.com/a.js"></script>', ['//cdn.example.com/a.js']],
  ['a.html', "<link rel=stylesheet href='//fonts.example.com/css'>", ['//fonts.example.com/css']],
  ['a.html', '<img src=//img.example.com/a.png>', ['//img.example.com/a.png']],
  ['a.html', '<img srcset="/a.png 1x, //img.example.com/b.png 2x">', ['//img.example.com/b.png']],
  ['a.html', '<div style="background:url(//img.example.com/a.png)">', ['//img.example.com/a.png']],
  ['a.html', '<meta http-equiv="refresh" content="0;url=//evil.example.com/">', ['//evil.example.com/']],
  ['a.svg', '<image xlink:href="//img.example.com/a.png"/>', ['//img.example.com/a.png']],
  ['a.css', '@font-face{src:url(//fonts.example.com/f.woff2)}', ['//fonts.example.com/f.woff2']],
  ['a.css', '@import "//fonts.example.com/f.css";', ['//fonts.example.com/f.css']],
  ['a.css', ".a{background:url( '//img.example.com/a.png' )}", ['//img.example.com/a.png']],
  ['a.js', 'new WebSocket("wss://push.example.com/ws")', ['wss://push.example.com/ws']],
  ['a.js', 'new WebSocket(`ws://10.0.0.1:80/x`)', ['ws://10.0.0.1:80/x']],
  ['a.js', 'fetch("https:\\/\\/api.example.com\\/x")', ['https://api.example.com/x']],
  ['a.js', 's.src="//cdn.example.com/a.js"', ['//cdn.example.com/a.js']],
  ['a.js', 'fetch("HTTPS://API.example.com")', ['HTTPS://API.example.com']],
  ['a.json', '{"start_url":"//app.example.com/"}', ['//app.example.com/']],
]

for (const [file, text, expected] of CASES) {
  test(`finds the external URL in ${file}: ${text}`, () => {
    expect(externalUrls(text, file)).toEqual(expected)
  })
}

test('local paths, comments and code are not external URLs', () => {
  const html = '<a href="/pos/"></a><img srcset="/a.png 1x,/b.png 2x"><link href="./a.css">'
  expect(externalUrls(html, 'a.html')).toEqual([])
  expect(externalUrls('.a{background:url(/assets/a.png)} /* // note */ .b{content:"//"}', 'a.css')).toEqual([])
  expect(externalUrls('const r=/^https?:\\/\\//u,a="//",b=`/${x}//y`,c=1 // note', 'a.js')).toEqual([])
})
