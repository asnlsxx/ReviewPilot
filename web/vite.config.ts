import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'
import { readFileSync } from 'node:fs'

export default defineConfig(({ mode }) => ({
  plugins: [tailwindcss(), mode === 'showcase' && {
    name: 'reviewpilot-showcase',
    generateBundle() {
      const files = ['index.json', 'THIRD_PARTY_NOTICES.txt', 'demo-goose.json', 'demo-hermes.json',
        'demo-autogpt.json', 'demo-django-v1.json', 'demo-django-v2.json', 'demo-parcel-v1.json', 'demo-parcel-v2.json']
      for (const name of files) {
        const fileName = 'showcase/' + name
        this.emitFile({ type: 'asset', fileName, source: readFileSync(fileName) })
      }
    },
  }],
  server: { proxy: { '/api': { target: 'http://127.0.0.1:8765', changeOrigin: false } } },
}))
