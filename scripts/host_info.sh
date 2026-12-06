#!/usr/bin/env bash
# Record host details that are not visible from inside a container
# (Docker/Compose versions, resources Docker Desktop gives the VM).
#   bash scripts/host_info.sh            -> results/host_<timestamp>.txt
# Works on Linux / WSL2 and macOS (falls back to sysctl / sw_vers on macOS).
set -u
out="results/host_$(date +%Y%m%d_%H%M%S).txt"
mkdir -p results
{
  echo "# date";            date -Is 2>/dev/null || date -u +%Y-%m-%dT%H:%M:%S%z
  echo; echo "# uname";     uname -a
  echo; echo "# os"
  if [ -r /etc/os-release ]; then
    grep -E '^(NAME|VERSION)=' /etc/os-release
  elif command -v sw_vers >/dev/null 2>&1; then
    sw_vers
  fi
  echo; echo "# cpu"
  if command -v lscpu >/dev/null 2>&1; then
    lscpu | grep -E 'Model name|^CPU\(s\)|Thread|Core'
  elif [ "$(uname -s)" = "Darwin" ]; then
    echo "Model name: $(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
    echo "CPU(s): $(sysctl -n hw.ncpu 2>/dev/null)"
    echo "Physical cores: $(sysctl -n hw.physicalcpu 2>/dev/null)"
  else
    nproc 2>/dev/null || getconf _NPROCESSORS_ONLN
  fi
  echo; echo "# memory"
  if command -v free >/dev/null 2>&1; then
    free -h
  elif [ "$(uname -s)" = "Darwin" ]; then
    echo "Total: $(( $(sysctl -n hw.memsize) / 1024 / 1024 / 1024 )) GiB"
  fi
  echo; echo "# windows"
  if command -v cmd.exe >/dev/null 2>&1; then cmd.exe /c ver | tr -d '\r'; else echo "not WSL"; fi
  echo; echo "# docker";    docker version --format 'client {{.Client.Version}} / server {{.Server.Version}}'
  echo; echo "# compose";   docker compose version
  echo; echo "# docker info"; docker info --format 'CPUs={{.NCPU}} Mem={{.MemTotal}} OS={{.OperatingSystem}} Kernel={{.KernelVersion}}'
  echo; echo "# images";    docker compose images
} > "$out" 2>&1
echo "wrote $out"
