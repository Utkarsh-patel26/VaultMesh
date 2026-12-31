'use strict'
const vscode = require('vscode')
const http = require('node:http')
const { dirname, basename } = require('node:path').posix

const scheme = 'vaultmesh'
const secret = 'vaultmesh.local'
const maxSize = 32 * 1024 * 1024

class Files {
  constructor(context) {
    this.context = context
    this.changes = new vscode.EventEmitter()
    this.onDidChangeFile = this.changes.event
  }

  async request(route, path, content) {
    const port = this.context.globalState.get('port')
    if (!Number.isInteger(port)) throw vscode.FileSystemError.Unavailable('Run VaultMesh: Connect')
    const credential = await this.context.secrets.get(secret + port)
    if (!credential) throw vscode.FileSystemError.NoPermissions('Run VaultMesh: Connect')
    const headers = { Authorization: 'Bearer ' + credential }
    if (content !== undefined) headers['Content-Length'] = content.byteLength
    return new Promise((resolve, reject) => {
      const unavailable = () => reject(vscode.FileSystemError.Unavailable('Check VaultMesh and the file size'))
      const req = http.request({
        hostname: '127.0.0.1', port, headers, method: content === undefined ? 'GET' : 'PUT',
        path: '/api/' + route + '?' + new URLSearchParams({path})
      }, res => {
        if (res.statusCode !== 200) {
          res.resume()
          if (res.statusCode === 404) return reject(vscode.FileSystemError.FileNotFound(path))
          if ([401, 403].includes(res.statusCode)) return reject(vscode.FileSystemError.NoPermissions(path))
          return unavailable()
        }
        const chunks = []
        let size = 0
        res.on('error', unavailable)
        res.on('data', part => {
          size += part.length
          if (size > maxSize) {
            res.destroy()
            return unavailable()
          }
          chunks.push(part)
        })
        res.on('end', () => resolve(Buffer.concat(chunks)))
      })
      req.setTimeout(30000, () => req.destroy(new Error('Timeout')))
      req.on('error', unavailable)
      req.end(content)
    })
  }

  async rows(path) {
    return JSON.parse((await this.request('list', path)).toString()).rows
  }

  async stat(uri) {
    if (uri.path === '/') return {type: vscode.FileType.Directory, size: 0, mtime: 0, ctime: 0}
    const row = (await this.rows(dirname(uri.path))).find(r => r.name === basename(uri.path))
    if (!row) throw vscode.FileSystemError.FileNotFound(uri)
    return {type: row.dir ? vscode.FileType.Directory : vscode.FileType.File,
      size: row.size, mtime: row.mtime * 1000, ctime: 0}
  }

  async readDirectory(uri) {
    return (await this.rows(uri.path)).map(r => [r.name, r.dir ? vscode.FileType.Directory : vscode.FileType.File])
  }

  readFile(uri) { return this.request('file', uri.path) }

  async writeFile(uri, content, options) {
    if (content.byteLength > maxSize) throw vscode.FileSystemError.Unavailable('Maximum size is 32 MiB')
    const current = (await this.rows(dirname(uri.path))).find(r => r.name === basename(uri.path))
    if (!current && !options.create) throw vscode.FileSystemError.FileNotFound(uri)
    if (current && !options.overwrite) throw vscode.FileSystemError.FileExists(uri)
    if (current?.dir) throw vscode.FileSystemError.FileIsADirectory(uri)
    await this.request('file', uri.path, content)
    this.changes.fire([{uri, type: current ? vscode.FileChangeType.Changed : vscode.FileChangeType.Created}])
  }

  watch() { return new vscode.Disposable(() => {}) }
  delete() { throw vscode.FileSystemError.NoPermissions() }
  rename() { throw vscode.FileSystemError.NoPermissions() }
  createDirectory() { throw vscode.FileSystemError.NoPermissions() }
}

function activate(context) {
  const files = new Files(context)
  const command = (name, fn) => context.subscriptions.push(vscode.commands.registerCommand('vaultmesh.' + name, fn))
  context.subscriptions.push(files.changes, vscode.workspace.registerFileSystemProvider(scheme, files,
    {isCaseSensitive: false}))
  command('connect', async () => {
    const port = Number(await vscode.window.showInputBox({title: 'VaultMesh local API port', value: '8765'}))
    if (!Number.isInteger(port) || port < 1 || port > 65535) return
    const value = await vscode.window.showInputBox({title: 'VaultMesh API key', password: true, ignoreFocusOut: false})
    if (!value) return
    const old = context.globalState.get('port')
    await context.secrets.store(secret + port, value.trim())
    await context.globalState.update('port', port)
    if (old && old !== port) await context.secrets.delete(secret + old)
    await vscode.commands.executeCommand('vaultmesh.browse')
  })
  command('browse', async () => {
    const uri = vscode.Uri.parse('vaultmesh:/')
    await files.readDirectory(uri)
    await vscode.commands.executeCommand('vscode.openFolder', uri, true)
  })
  command('disconnect', async () => {
    await context.secrets.delete(secret + context.globalState.get('port'))
    await context.globalState.update('port', undefined)
  })
}

module.exports = {activate, Files}
