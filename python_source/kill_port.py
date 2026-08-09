"""
Cross-platform utility to kill any process listening on a given TCP port.

Works on Linux, macOS, and Windows using stdlib only (psutil is NOT a
dependency — the app has no pip-installed deps besides Piper/Flask).
"""

import logging
import os
import platform
import signal
import subprocess
import sys
from typing import List

logger = logging.getLogger(__name__)


def _is_windows() -> bool:
    return platform.system() == "Windows"


def _is_linux_or_mac() -> bool:
    return platform.system() in ("Linux", "Darwin")


def _find_pids_via_lsof(port: int) -> List[str]:
    """Use lsof (Linux/macOS) to find PIDs on a port."""
    try:
        out = subprocess.check_output(
            ["lsof", "-t", "-i", f":{port}"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return [p for p in out.splitlines() if p]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []


def _find_pids_via_ss(port: int) -> List[str]:
    """Use ss (Linux) as a fallback when lsof is unavailable."""
    try:
        # ss -tlnp shows LISTEN sockets with process info
        out = subprocess.check_output(
            ["ss", "-tlnp"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        pids = []
        for line in out.splitlines():
            if f":{port} " in line or f":{port}\t" in line:
                # Process info looks like: users:(("python",pid=1234,fd=3))
                start = line.find("pid=")
                if start != -1:
                    pid_str = line[start + 4 :].split(",")[0].strip()
                    try:
                        int(pid_str)
                        pids.append(pid_str)
                    except ValueError:
                        pass
        return pids
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []


def _find_pids_via_netstat(port: int) -> List[str]:
    """Use netstat as another Linux fallback."""
    try:
        out = subprocess.check_output(
            ["netstat", "-tlnp"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        pids = []
        for line in out.splitlines():
            if f":{port} " in line:
                parts = line.strip().split()
                if parts and parts[-1] and "/" in parts[-1]:
                    pid_str = parts[-1].split("/")[0]
                    try:
                        int(pid_str)
                        pids.append(pid_str)
                    except ValueError:
                        pass
        return pids
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []


def _find_pids_windows(port: int) -> List[str]:
    """Use Windows netstat to find PIDs on a port."""
    try:
        # netstat -ano on Windows outputs lines like:
        #   TCP    0.0.0.0:5002    0.0.0.0:0    LISTENING    12345
        out = subprocess.check_output(
            ["netstat", "-ano"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        pids = []
        for line in out.splitlines():
            parts = line.split()
            # Look for lines ending with LISTENING and matching port
            if len(parts) >= 5 and parts[-1] == "LISTENING":
                local_addr = parts[1]
                if ":" in local_addr:
                    addr_port = local_addr.rsplit(":", 1)[1]
                    if addr_port == str(port):
                        pid_str = parts[-1].replace("LISTENING", "").strip()
                        # In some outputs the PID is the 5th column
                        pid_str = parts[4] if len(parts) > 4 else ""
                        if pid_str:
                            pids.append(pid_str)
        return pids
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []


def _find_pids_windows_fallback(port: int) -> List[str]:
    """Use PowerShell to find PIDs — more reliable on Windows."""
    try:
        # Build the PowerShell script via str.format to avoid
        # f-string double-brace escaping issues with regex $().
        script = (
            "$port = {port}; "
            "$pids = @(); "
            "$conns = netstat -ano | Where-Object "
            "{{$_ -match ':{0}\\d+\\s+LISTENING' "
            "-and $_ -match ':{0}\\b'}}; "
            "foreach ($c in $conns) {{ "
            "  $parts = $c -split '\\s+'; "
            "  if ($parts.Count -ge 5 -and $parts[4] -ne 'LISTENING') "
            "    $pids += $parts[4]; "
            "}}; "
            "Write-Output ($pids -join ',')"
        ).format(port=port)
        out = subprocess.check_output(
            ["powershell", "-Command", script],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return [p for p in out.split(",") if p.strip().isdigit()]
    except Exception:
        return []


def _kill_pid(pid: int, force: bool = True) -> bool:
    """Kill a single PID. Returns True if successful."""
    try:
        if _is_windows():
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
        else:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        logger.info("Killed PID %d", pid)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        # Already gone or we don't have permission
        return False
    except subprocess.TimeoutExpired:
        return False


def kill_port(port: int, attempts: int = 2, delay: float = 1.0) -> int:
    """Kill any process listening on *port*.

    Waits until the port is truly free before returning.
    Returns the number of processes killed.
    """
    import socket
    import time

    total_killed = 0

    for attempt in range(1, attempts + 1):
        pids = _get_pids_for_port(port)
        if not pids:
            logger.info("Port %d: no processes found (attempt %d/%d)", port, attempt, attempts)
            return total_killed

        logger.info("Port %d: found PIDs %s (attempt %d/%d)", port, pids, attempt, attempts)

        seen = set()
        unique_pids = []
        for p in pids:
            if p not in seen:
                seen.add(p)
                unique_pids.append(int(p))

        for pid in unique_pids:
            if _kill_pid(pid):
                total_killed += 1

        if attempt < attempts:
            logger.info("Waiting %ss for port %d to be released...", delay, port)
            time.sleep(delay)

    # After killing, wait and verify the port is truly free.
    for wait_attempt in range(60):  # up to 30 seconds
        pids = _get_pids_for_port(port)
        if not pids:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
                s.close()
                logger.info("Port %d: verified free after %d wait iterations", port, wait_attempt + 1)
                break
            except OSError as e:
                s.close()
                logger.info("Port %d: bind test failed (%s), waiting...", port, e)
                time.sleep(0.5)
                continue
        logger.info("Port %d: still has PIDs %s, waiting...", port, pids)
        time.sleep(0.5)

    if total_killed:
        logger.info("Killed %d process(es) on port %d", total_killed, port)
    return total_killed


def _get_pids_for_port(port: int) -> List[str]:
    """Find PIDs listening on a given port, using platform-specific methods."""
    if _is_windows():
        pids = _find_pids_windows(port)
        if not pids:
            pids = _find_pids_windows_fallback(port)
        return pids

    if _is_linux_or_mac():
        pids = _find_pids_via_lsof(port)
        if not pids:
            pids = _find_pids_via_ss(port)
        if not pids:
            pids = _find_pids_via_netstat(port)
        return pids

    return []
