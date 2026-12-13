import { readFileSync } from 'node:fs'
import type { FullConfig } from '@nekosu/maa-tools'

const pin = readFileSync(new URL('./requirements-maafw.txt', import.meta.url), 'utf8').trim()
const version = /^maafw==(\d+\.\d+\.\d+)$/.exec(pin)
if (!version) throw new Error('Expected maafw==X.Y.Z in requirements-maafw.txt')

const config: FullConfig = {
  cwd: import.meta.dirname,
  maaVersion: version[1],
  interfacePath: 'assets/interface.json',
  check: {}
}

export default config
