"""Commander / J-Link helpers for live throughput runs."""
from __future__ import annotations

import platform
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

import config
from src import logutil

CONFIG = config.CONFIG
PRELIM_FACTS: dict = {}

# Alias smoke-style loggers
log = logutil.log
log_step = logutil.log_step
log_ok = logutil.log_ok
log_fail = logutil.log_fail
log_info = logutil.log_info
log_warn = logutil.log_warn

def is_windows() -> bool:
    return platform.system().lower().startswith("win")


def require_config(key: str) -> str:
    value = (CONFIG.get(key) or "").strip()
    if not value:
        raise SystemExit(
            f"[FAIL] CONFIG['{key}'] is empty. Edit the CONFIG block at the top."
        )
    return value


def resolve_commander() -> Path:
    raw = Path(require_config("commander_path"))
    if raw.is_dir():
        name = "commander.exe" if is_windows() else "commander"
        candidate = raw / name
        if not candidate.exists():
            raise SystemExit(
                f"[FAIL] {name} not found inside directory: {raw}\n"
                f"       Point commander_path at the folder that contains {name}, "
                f"or at {name} itself."
            )
        return candidate
    if not raw.exists():
        raise SystemExit(f"[FAIL] commander not found: {raw}")
    return raw


def resolve_existing(path_str: str, label: str) -> Path:
    path = Path(path_str)
    if not path.exists():
        raise SystemExit(f"[FAIL] {label} not found: {path}")
    return path


def run_cmd(
    cmd: list[str],
    *,
    timeout: float | None = 60,
    stream: bool = False,
    log_path: Path | None = None,
    echo: bool | None = None,
) -> subprocess.CompletedProcess:
    """
    stream=False: capture; print only if echo (default: console_stream_live).
    stream=True: read child stdout; always save to log_path when set.
    echo=None → config console_stream_live (default False).
    """
    from src import console as cons

    if echo is None:
        echo = cons.stream_live_enabled()
    pretty = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    log_info(f"Running{' (stream)' if stream else ''}: {pretty}")
    if log_path is not None:
        log_info(f"Saving command log to: {log_path}")
        log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stream and log_path is not None:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
            )
            chunks: list[str] = []
            assert proc.stdout is not None
            with log_path.open("w", encoding="utf-8", errors="replace") as fh:
                fh.write(f"$ {pretty}\n")
                for line in proc.stdout:
                    if echo:
                        sys.stdout.write(line)
                        sys.stdout.flush()
                    fh.write(line)
                    chunks.append(line)
                rc = proc.wait(timeout=timeout)
            text = "".join(chunks)
            cp = subprocess.CompletedProcess(cmd, rc, stdout=text, stderr="")
        elif stream:
            rc = subprocess.run(cmd, timeout=timeout).returncode
            cp = subprocess.CompletedProcess(cmd, rc, stdout="", stderr="")
        else:
            cp = subprocess.run(
                cmd,
                timeout=timeout,
                capture_output=True,
                text=True,
                errors="replace",
            )
            if log_path is not None:
                body = ""
                if cp.stdout:
                    body += cp.stdout
                if cp.stderr:
                    body += (("\n" if body else "") + cp.stderr)
                log_path.write_text(f"$ {pretty}\n{body}", encoding="utf-8")
    except FileNotFoundError as exc:
        log_fail(f"Executable not found: {exc}")
        raise SystemExit(1) from exc
    except subprocess.TimeoutExpired:
        log_fail(f"Command timed out after {timeout}s")
        raise SystemExit(1)

    if not stream and echo:
        if cp.stdout:
            log("--- stdout ---")
            log(cp.stdout.rstrip())
        if cp.stderr:
            log("--- stderr ---")
            log(cp.stderr.rstrip())
    log_info(f"exit code = {cp.returncode}")
    return cp


def ip_args() -> list[str]:
    # Commander 1.24 wants --ip (not short -ip; -ip is parsed as -i -p)
    return ["--ip", require_config("jlink_ip")]


def device_args() -> list[str]:
    return [
        "--device",
        require_config("device"),
        "--speed",
        str(CONFIG.get("speed") or "1000"),
    ]


def pump_output(proc: subprocess.Popen, log_path: Path) -> None:
    assert proc.stdout is not None
    with log_path.open("w", encoding="utf-8", errors="replace") as fh:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            fh.write(line)


def run_console_with_timeout(
    cmd: list[str],
    *,
    log_path: Path,
    seconds: int | None,
    on_line: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    echo: bool | None = None,
) -> int:
    """
    Run commander rtt/vcom connect. Always write to log_path.
    echo=None → config console_stream_live (default False: no raw RTT on console).
    """
    from src import console as cons

    if echo is None:
        echo = cons.stream_live_enabled()
    pretty = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    if seconds is None:
        log_info(f"RTT connect (hold open): {pretty}")
    else:
        log_info(f"RTT connect (max {seconds}s): {pretty}")
    log_info(f"Saving capture to: {log_path}")

    creationflags = 0
    if is_windows() and hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]

    def pump() -> None:
        assert proc.stdout is not None
        with log_path.open("w", encoding="utf-8", errors="replace") as fh:
            for line in proc.stdout:
                if echo:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                fh.write(line)
                fh.flush()
                if on_line is not None:
                    try:
                        on_line(line)
                    except Exception as exc:
                        log_warn(f"on_line callback error: {exc}")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        creationflags=creationflags,
    )
    reader = threading.Thread(target=pump, daemon=True)
    reader.start()

    start = time.time()
    try:
        while True:
            if proc.poll() is not None:
                break
            if stop_event is not None and stop_event.is_set():
                log_info("stop_event set — closing RTT early")
                break
            if seconds is not None and (time.time() - start) >= seconds:
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        log_info("Ctrl+C — closing console...")
    finally:
        stop_commander_process(proc)
        reader.join(timeout=2)

    size = log_path.stat().st_size if log_path.exists() else 0
    log_info(f"Capture size: {size} bytes")
    return proc.returncode if proc.returncode is not None else -1


def stop_commander_process(proc: subprocess.Popen) -> None:
    """Force-release the probe: terminate, then kill process tree on Windows."""
    if proc.poll() is not None:
        return
    log_info(f"Stopping Commander console (pid={proc.pid})...")
    try:
        proc.terminate()
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    except Exception:
        pass

    if is_windows():
        # Process tree kill — plain terminate often leaves commander.exe holding -ip
        log_warn("terminate timed out — taskkill /F /T on commander tree")
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except Exception as exc:
            log_warn(f"taskkill failed: {exc}")
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
        return

    log_warn("terminate timed out — kill()")
    try:
        proc.kill()
        proc.wait(timeout=5)
    except Exception as exc:
        log_warn(f"kill failed: {exc}")

def flash_application(commander: Path, *, log_path: Path | None = None) -> None:
    """Write the application .out and leave the DUT halted (no reset)."""
    from src import console as cons

    log_step("F1", "Flash application (halt, no reset)")
    app = resolve_existing(require_config("app_out"), "app_out")
    log_info(f"App : {app}")
    log_info(f"DUT / J-Link IP: {CONFIG.get('jlink_ip')}")
    done = threading.Event()

    def _spin() -> None:
        cons.progress_until(done, ["Flashing application"])

    spinner = threading.Thread(target=_spin, daemon=True)
    spinner.start()
    try:
        cp = run_cmd(
            [str(commander), "flash", str(app), "--halt", *device_args(), *ip_args()],
            timeout=180,
            stream=True,
            log_path=log_path,
            echo=None,
        )
    finally:
        done.set()
        spinner.join(timeout=1.0)
    if cp.returncode != 0:
        log_fail("Application flash failed — see flash_app.log")
        if log_path and log_path.exists():
            log(log_path.read_text(encoding="utf-8", errors="replace")[-2000:])
        raise SystemExit(1)
    log_ok("Application flash done (DUT halted)")


def flash_nwp_firmware(commander: Path, *, log_path: Path | None = None) -> None:
    """Write NWP firmware with --noreset (DUT stays halted if app was just flashed)."""
    from src import console as cons

    log_step("F2", "Flash NWP firmware (no reset)")
    nwp = resolve_existing(require_config("nwp_bin"), "nwp_bin")
    nwp_addr = CONFIG.get("nwp_address") or "0x11200000"
    log_info(f"NWP : {nwp} @ {nwp_addr}")
    log_info(f"DUT / J-Link IP: {CONFIG.get('jlink_ip')}")
    done = threading.Event()

    def _spin() -> None:
        cons.progress_until(done, ["Flashing NWP firmware"])

    spinner = threading.Thread(target=_spin, daemon=True)
    spinner.start()
    try:
        cp = run_cmd(
            [
                str(commander),
                "flash",
                str(nwp),
                "--noreset",
                "--address",
                str(nwp_addr),
                *device_args(),
                *ip_args(),
            ],
            timeout=180,
            stream=True,
            log_path=log_path,
            echo=None,
        )
    finally:
        done.set()
        spinner.join(timeout=1.0)
    if cp.returncode != 0:
        log_fail("NWP flash failed — see flash_nwp.log")
        if log_path and log_path.exists():
            log(log_path.read_text(encoding="utf-8", errors="replace")[-2000:])
        raise SystemExit(1)
    log_ok("NWP flash done")


def device_reset(commander: Path, *, log_path: Path | None = None) -> None:
    log_step("F3", "Device reset")
    cp = run_cmd(
        [str(commander), "device", "reset", *ip_args()],
        timeout=60,
        stream=True,
        log_path=log_path,
    )
    if cp.returncode != 0:
        log_fail("Reset failed (expected: commander device reset --ip ...)")
        raise SystemExit(1)
    log_ok("Device reset done")


def step_flash(commander: Path) -> None:
    """Smoke CLI: app + NWP + reset in one go."""
    log_step("F", "Flash application + NWP + device reset")
    flash_application(commander)
    flash_nwp_firmware(commander)
    device_reset(commander)
    PRELIM_FACTS["last_flash_ok"] = True

def elf_symbol_address(elf_path: Path, symbol: str) -> str | None:
    """Return '0x........' for a global/local data symbol, or None."""
    try:
        data = elf_path.read_bytes()
    except OSError:
        return None
    if data[:4] != b"\x7fELF":
        return None

    import struct

    ei_class = data[4]  # 1=32-bit, 2=64-bit
    ei_data = data[5]  # 1=little, 2=big
    endian = "<" if ei_data == 1 else ">"
    try:
        if ei_class == 1:
            (
                _e_type,
                _e_machine,
                _e_version,
                _e_entry,
                _e_phoff,
                e_shoff,
                _e_flags,
                _e_ehsize,
                _e_phentsize,
                _e_phnum,
                e_shentsize,
                e_shnum,
                e_shstrndx,
            ) = struct.unpack_from(endian + "HHIIIIIHHHHHH", data, 16)
            sh_fmt = endian + "IIIIIIIIII"
            sh_size = 40
            sym_fmt = endian + "IIIBBH"
            sym_size = 16
            st_name_idx, st_value_idx = 0, 1
        elif ei_class == 2:
            (
                _e_type,
                _e_machine,
                _e_version,
                _e_entry,
                _e_phoff,
                e_shoff,
                _e_flags,
                _e_ehsize,
                _e_phentsize,
                _e_phnum,
                e_shentsize,
                e_shnum,
                e_shstrndx,
            ) = struct.unpack_from(endian + "HHIQQQIHHHHHH", data, 16)
            sh_fmt = endian + "IIQQQQIIQQ"
            sh_size = 64
            sym_fmt = endian + "IBBHQQ"
            sym_size = 24
            st_name_idx, st_value_idx = 0, 4
        else:
            return None
    except struct.error:
        return None

    if e_shentsize == 0 or e_shnum == 0:
        return None

    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        fields = struct.unpack_from(sh_fmt, data, off)
        # ELF32: name,type,flags,addr,offset,size,link,info,addralign,entsize
        # ELF64: name,type,flags,addr,offset,size,link,info,addralign,entsize
        sections.append(
            {
                "name_off": fields[0],
                "type": fields[1],
                "offset": fields[4],
                "size": fields[5],
                "link": fields[6],
                "entsize": fields[9],
            }
        )

    # Section header string table
    if e_shstrndx >= len(sections):
        return None
    shstr = sections[e_shstrndx]
    shstrtab = data[shstr["offset"] : shstr["offset"] + shstr["size"]]

    def sec_name(sec: dict) -> str:
        o = sec["name_off"]
        end = shstrtab.find(b"\x00", o)
        return shstrtab[o:end].decode("ascii", errors="replace") if end >= 0 else ""

    SHT_SYMTAB = 2
    for sec in sections:
        if sec["type"] != SHT_SYMTAB:
            continue
        if sec["link"] >= len(sections):
            continue
        strtab_sec = sections[sec["link"]]
        strtab = data[strtab_sec["offset"] : strtab_sec["offset"] + strtab_sec["size"]]
        entsize = sec["entsize"] or sym_size
        count = sec["size"] // entsize if entsize else 0
        for i in range(count):
            sym = struct.unpack_from(sym_fmt, data, sec["offset"] + i * entsize)
            name_off = sym[st_name_idx]
            value = sym[st_value_idx]
            end = strtab.find(b"\x00", name_off)
            if end < 0:
                continue
            name = strtab[name_off:end].decode("ascii", errors="replace")
            if name == symbol:
                return f"0x{value:08X}"
    return None


def resolve_rtt_blockaddress() -> str | None:
    """CONFIG override, else parse _SEGGER_RTT from app_out ELF (what Ozone uses)."""
    configured = (CONFIG.get("rtt_blockaddress") or "").strip()
    if configured:
        log_info(f"Using CONFIG rtt_blockaddress={configured}")
        return configured

    app = (CONFIG.get("app_out") or "").strip()
    if not app:
        log_warn("No rtt_blockaddress and no app_out — Commander must auto-find RTT")
        return None
    path = Path(app)
    if not path.exists():
        log_warn(f"app_out not found for RTT symbol lookup: {path}")
        return None

    addr = elf_symbol_address(path, "_SEGGER_RTT")
    if addr:
        log_ok(f"Resolved _SEGGER_RTT from {path.name} -> {addr}")
        PRELIM_FACTS["rtt_blockaddress"] = addr
        PRELIM_FACTS["rtt_blockaddress_source"] = str(path)
        return addr

    log_warn(
        f"Could not find _SEGGER_RTT in {path}. "
        "In Ozone/ELF set CONFIG['rtt_blockaddress'], or run: nm app.out | findstr SEGGER_RTT"
    )
    return None

def _rtt_cmd(
    commander: Path,
    *,
    idle_timeout: int | None = None,
    noreset: bool | None = None,
) -> list[str]:
    cmd = [
        str(commander),
        "rtt",
        "connect",
        *device_args(),
        *ip_args(),
    ]
    if noreset is None:
        noreset = bool(CONFIG.get("rtt_noreset", True))
    if noreset:
        cmd.append("--noreset")
    else:
        log_info("RTT connect will reset the target (no --noreset) to catch boot prints")
    block = resolve_rtt_blockaddress()
    if block:
        cmd.extend(["--blockaddress", block])
    else:
        log_warn(
            "No --blockaddress — Commander may fail with "
            "'RTT control block could not be found' (Ozone still works)."
        )
    endmarker = (CONFIG.get("endmarker") or "").strip()
    if endmarker:
        cmd.extend(["--endmarker", endmarker])
        log_info(f"RTT endmarker: {endmarker!r}")
    # RTT supports --timeout (idle / no-data). Do NOT pass it to vcom.
    if idle_timeout is None:
        idle_timeout = int(CONFIG.get("rtt_idle_timeout_seconds") or 3600)
    cmd.extend(["--timeout", str(max(idle_timeout, 5))])
    return cmd


def step_environment(out_dir: Path) -> None:
    log_step("P0", "Environment")
    log_info(f"Python: {sys.version.split()[0]}")
    log_info(f"OS: {platform.system()} {platform.release()} ({platform.machine()})")
    log_info(f"CWD: {Path.cwd()}")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_ok(f"Output dir ready: {out_dir.resolve()}")
    PRELIM_FACTS["python"] = sys.version.split()[0]
    PRELIM_FACTS["os"] = f"{platform.system()} {platform.release()}"
    PRELIM_FACTS["cwd"] = str(Path.cwd())


def step_commander_version(commander: Path) -> None:
    log_step("P1", "Commander path + version")
    log_ok(f"commander: {commander}")
    cp = run_cmd([str(commander), "--version"], timeout=30)
    if cp.returncode != 0:
        log_fail("commander --version failed")
        raise SystemExit(1)
    text = (cp.stdout or "") + (cp.stderr or "")
    PRELIM_FACTS["commander_path"] = str(commander)
    PRELIM_FACTS["commander_version_raw"] = text.strip()
    if "1.24" in text or "1v24" in text:
        log_ok("Version looks like 1.24.x (expected pin)")
        PRELIM_FACTS["commander_pin_ok"] = True
    else:
        log_warn("Did not see '1.24' in version output.")
        PRELIM_FACTS["commander_pin_ok"] = False


