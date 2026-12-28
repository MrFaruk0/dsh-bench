// Runs inside the disposable Linux container. Only a scalar answer crosses
// back to the grader; there are no host bind mounts or shared session stores.
const fs = require('node:fs')
const { spawnSync } = require('node:child_process')
const { probe, overlay, prompt, pin } = JSON.parse(fs.readFileSync(0, 'utf8'))
const version = spawnSync('dsh', ['--version'], { encoding: 'utf8' })
if (version.status !== 0 || version.stdout.trim() !== pin) process.exit(1)
process.stdout.write(JSON.stringify({ type: 'version', value: version.stdout.trim() }) + '\n')
fs.writeFileSync('/tmp/probe.cjs', probe, { flag: 'wx' })
fs.writeFileSync('/tmp/run.yml', JSON.stringify(overlay), { flag: 'wx' })
const args = ['--profile', 'headless', '--patch', '/opt/native.yml', '--patch', '/tmp/run.yml']
if (prompt) {
  fs.writeFileSync('.gitkeep', '', { flag: 'wx' })
  args.push('--permission-mode', 'workspace-write', '--approval-policy', 'never', '--json', '-')
}
const result = spawnSync('dsh', args, {
  input: prompt ?? '', stdio: ['pipe', 'pipe', 'ignore'], maxBuffer: 8 * 1024 * 1024,
})
if (result.error) process.exit(1)
process.stdout.write(result.stdout)
if (result.stdout.length && result.stdout.at(-1) !== 10) process.stdout.write('\n')
process.exitCode = result.status ?? 1
if (prompt && result.status === 0) {
  let answer = ''
  try {
    const fd = fs.openSync('ANSWER.txt', fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK)
    const stat = fs.fstatSync(fd)
    if (stat.isFile() && stat.size <= 256) {
      const buf = Buffer.alloc(257)
      const n = fs.readSync(fd, buf)
      if (n <= 256) answer = buf.subarray(0, n).toString('utf8')
    }
    fs.closeSync(fd)
  } catch { /* A missing answer is graded as blank. */ }
  process.stdout.write(JSON.stringify({ type: 'submission', answer }) + '\n')
}
