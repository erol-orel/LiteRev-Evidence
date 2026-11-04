import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

// `npm run lint` is a gate of CI ("Build & checks"): an error fails the run. A rule turned off
// below says why; a site excepted in the code says why on its own line.
export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      globals: globals.browser,
    },
    rules: {
      // A name that starts with `_` is unused on purpose: a callback's argument, a caught error.
      '@typescript-eslint/no-unused-vars': ['error', {
        argsIgnorePattern: '^_', varsIgnorePattern: '^_', caughtErrorsIgnorePattern: '^_',
      }],
      // Off: some forty effects start a request and raise its loading flag, or reset local state
      // when a prop changes, before anything is awaited. That is the accepted pattern here, and
      // rewriting them is a refactor of its own, not a lint fix.
      'react-hooks/set-state-in-effect': 'off',
    },
  },
  {
    // A provider and the hooks that read its context live in one file: fast refresh reloads
    // such a file whole, which loses nothing a provider holds that the page does not rebuild.
    files: ['src/i18n/LanguageProvider.tsx', 'src/theme/ThemeProvider.tsx'],
    rules: {
      'react-refresh/only-export-components': 'off',
    },
  },
])
