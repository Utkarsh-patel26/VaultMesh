const assert = require('node:assert/strict')
const Module = require('node:module')
const http = require('node:http')
const original = Module._load
const fake = {
  FileType: {File: 1, Directory: 2}, FileChangeType: {Changed: 1},
  FileSystemError: {FileExists: () => Error('exists'), Unavailable: () => Error('failed')},
  EventEmitter: class { fire() {} }
}
Module._load = function (name, ...rest) {
  return name === 'vscode' ? fake : original.call(this, name, ...rest)
}
const {Files} = require('./extension')
Module._load = original

async function test() {
  let data = Buffer.from('first')
  const uri = {path: '/a & b.txt'}
  const server = http.createServer(async (req, res) => {
    assert.ok(req.headers.authorization?.startsWith('Bearer '))
    const url = new URL(req.url, 'http://127.0.0.1')
    if (url.pathname === '/api/list') {
      return res.end(JSON.stringify({rows:[{name: 'a & b.txt', size:data.length, mtime:1}]}))
    }
    assert.equal(url.searchParams.get('path'), uri.path)
    if (req.method === 'PUT') {
      const chunks = []
      for await (const chunk of req) chunks.push(chunk)
      data = Buffer.concat(chunks)
      return res.end('{}')
    }
    res.end(data)
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  try {
    const files = new Files({globalState:{get: () => server.address().port},
      secrets:{get: () => require('node:crypto').randomUUID()}})
    assert.deepEqual(await files.readDirectory({path:'/'}), [['a & b.txt',1]])
    assert.equal((await files.stat(uri)).size, 5)
    assert.equal((await files.readFile(uri)).toString(), 'first')
    await assert.rejects(files.writeFile(uri, data, {overwrite:false}), /exists/)
    await files.writeFile(uri, Buffer.from('second'), {overwrite:true})
    assert.equal((await files.readFile(uri)).toString(), 'second')
  } finally {
    server.close()
    server.closeAllConnections()
  }
}
test().catch(() => { process.exitCode = 1 })
