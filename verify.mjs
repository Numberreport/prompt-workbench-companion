#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(fileURLToPath(import.meta.url));
const python = existsSync('/Users/stormbreaker/.local/bin/python3.13')
  ? '/Users/stormbreaker/.local/bin/python3.13'
  : 'python3';

const result = spawnSync(
  python,
  ['-m', 'unittest', 'discover', '-s', join(root, 'tests'), '-p', 'test_*.py', '-v'],
  { stdio: 'inherit', cwd: root }
);

process.exit(result.status ?? 1);
