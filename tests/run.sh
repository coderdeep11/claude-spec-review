#!/usr/bin/env bash
# Run every test class at the same time. Prints one line per class, and the output of any that fail.
set -euo pipefail
cd "$(dirname "$0")"
grep -H -o -E '^class [A-Za-z]+\((unittest|MergeCase)' test_*.py | grep -v 'class MergeCase'  | sed -E 's/\.py:class ([A-Za-z]*).*/.\1/' |
  xargs -P 8 -I{} bash -c 'if out=$(python3 -m unittest {} 2>&1); then echo "ok    {}: $(grep "^Ran" <<<"$out")"; else echo "FAIL  {}"; echo "$out"; exit 1; fi'
