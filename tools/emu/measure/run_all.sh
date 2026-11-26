#!/bin/sh
# The main timing: 3 rounds, modes interleaved, one emulator at a time.
# Scenario: saved bench state -> 2.2 pretend s settle -> 1.5 s idle shooting screen ->
# MENU/SET, Up (Setup 4/5, "Self Timer Auto Off": a description that scrolls), 1.5 s ->
# 4 s of scrolling, measured.
# Run:  sh run_all.sh        then:  C:/Python314/python -P summary.py
cd "$(dirname "$0")"
PY=C:/Python314/python
COMMON="--warm 2.2 --idle 1.5 --open 1.5 --scroll 4 --taps menu,up"
for r in 1 2 3; do
  $PY -P harness.py --mode off   --tag r$r $COMMON
  $PY -P harness.py --mode noop  --tag r$r $COMMON
  $PY -P harness.py --mode on    --tag r$r $COMMON
  $PY -P harness.py --mode bench --tag r$r $COMMON
  $PY -P harness.py --mode bench --tag c$r $COMMON --client
done
