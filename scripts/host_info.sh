#!/usr/bin/env bash
# Record host details that are not visible from inside a container
# (Docker/Compose versions, resources Docker Desktop gives the VM).
#   bash scripts/host_info.sh            -> results/host_<timestamp>.txt
set -u
out="results/host_$(date +%Y%m%d_%H%M%S).txt"
mkdir -p results
{
  echo "# date";            date -Is
  echo; echo "# uname";     uname -a
  echo; echo "# os";        (cat /etc/os-release 2>/dev/null | grep -E '^(NAME|VERSION)=') || true
  echo; echo "# cpu";       (lscpu 2>/dev/null | grep -E 'Model name|^CPU\(s\)|Thread|Core') || nproc
  echo; echo "# memory";    free -h 2>/dev/null || true
  echo; echo "# windows";   (cmd.exe /c ver 2>/dev/null | tr -d '\r') || echo "not WSL"
  echo; echo "# docker";    docker version --format 'client {{.Client.Version}} / server {{.Server.Version}}'
  echo; echo "# compose";   docker compose version
  echo; echo "# docker info"; docker info --format 'CPUs={{.NCPU}} Mem={{.MemTotal}} OS={{.OperatingSystem}} Kernel={{.KernelVersion}}'
  echo; echo "# images";    docker compose images
} > "$out" 2>&1
echo "wrote $out"
