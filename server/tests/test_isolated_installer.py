"""The isolated provider installers (install.sh --isolated, install.ps1 -Isolated): what they set up stays sandboxed."""
import base64
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.serialization import load_pem_public_key

WEB = Path(__file__).resolve().parents[1] / "dynamis_server" / "web"
AGENT = Path(__file__).resolve().parents[2] / "clients" / "agent"
PRIVATE = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10", "fc00::/7", "fe80::/10"]


def _units(tmp_path: Path, **values: str) -> dict[str, dict[str, list[str]]]:
    """Run install.sh's own iso_write_units with the values the installer would compute, and parse the result."""
    script = (WEB / "install.sh").read_text()
    start = script.index("iso_write_units() {")
    body = script[start:script.index("\n}\n", start) + 3]
    defaults = {"iso_root": "/opt/dynamis", "iso_port": "11435", "iso_modprobe": "", "iso_groups": "",
                "iso_devices": "DeviceAllow=char-drm rw", "iso_agent_devices": "", "iso_allow": "localhost",
                "iso_relay": "wss://dynamis.example/v1/tunnel", "isolation_mode": "user", "iso_placements": "on",
                "iso_wallet_arg": ""}
    defaults.update(values)
    setup = "".join(f"{k}='{v}'\n" for k, v in defaults.items())
    out = tmp_path / "units"
    out.mkdir()
    subprocess.run(["sh", "-c", setup + body + f'iso_write_units "{out}"'], check=True)
    parsed = {}
    for unit in out.iterdir():
        keys: dict[str, list[str]] = {}
        for line in unit.read_text().splitlines():
            if "=" in line and not line.startswith(("#", "[")):
                k, v = line.split("=", 1)
                keys.setdefault(k, []).append(v)
        parsed[unit.name] = keys
    return parsed


def test_install_sh_is_plain_posix_sh():
    data = (WEB / "install.sh").read_bytes()
    assert data.isascii()
    subprocess.run(["sh", "-n", str(WEB / "install.sh")], check=True)


def test_both_isolated_services_run_sandboxed_without_the_private_network(tmp_path):
    units = _units(tmp_path)
    for name in ("dynamis-engine.service", "dynamis-agent.service"):
        u = units[name]
        for key, value in {"DynamicUser": "yes", "ProtectHome": "yes", "ProtectSystem": "strict", "PrivateTmp": "yes",
                           "NoNewPrivileges": "yes", "DevicePolicy": "closed", "RestrictSUIDSGID": "yes"}.items():
            assert u[key] == [value], (name, key)
        assert u["CapabilityBoundingSet"] == [""]
        assert u["IPAddressDeny"][0].split() == PRIVATE
        assert u["IPAddressAllow"] == ["localhost"]
    engine, agent = units["dynamis-engine.service"], units["dynamis-agent.service"]
    assert "OLLAMA_HOST=127.0.0.1:11435" in engine["Environment"]
    assert engine["DeviceAllow"] == ["char-drm rw"] and "DeviceAllow" not in agent
    assert agent["MemoryDenyWriteExecute"] == ["yes"] and agent["SystemCallFilter"] == ["@system-service"]
    assert agent["ExecStart"] == ["/opt/dynamis/bin/dynamis-agent -server wss://dynamis.example/v1/tunnel "
                                  "-engine http://127.0.0.1:11435 -isolation user -accept-placements on"]
    # systemd expands $VAR in Exec lines itself: the shell's own counters must reach it as $$.
    pre = agent["ExecStartPre"][0]
    assert "$$((i+1))" in pre and "$$i -lt 120" in pre and not re.search(r"(?<!\$)\$i\b", pre)


def test_the_windows_distro_declares_vm_and_a_wallet_is_passed_through(tmp_path):
    units = _units(tmp_path, isolation_mode="vm", iso_wallet_arg=" -wallet 0x" + "ab" * 20,
                   iso_allow="localhost 10.255.255.254")
    agent = units["dynamis-agent.service"]
    assert agent["ExecStart"][0].endswith("-isolation vm -accept-placements on -wallet 0x" + "ab" * 20)
    assert agent["IPAddressAllow"] == ["localhost 10.255.255.254"]


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd-analyze (Linux)")
def test_units_pass_systemd_analyze_verify(tmp_path):
    units = tmp_path / "units"
    _units(tmp_path)
    result = subprocess.run(["systemd-analyze", "verify", *map(str, units.iterdir())], capture_output=True, text=True)
    problems = [l for l in result.stderr.splitlines() if "dynamis-" in l and "is not executable" not in l]
    assert not problems, problems


def test_one_release_key_in_both_installers_and_the_agent_folder():
    pem = (AGENT / "release-public.pem").read_bytes()
    numbers = load_pem_public_key(pem).public_numbers()
    sh_pem = re.search(r"-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----", (WEB / "install.sh").read_text(), re.S)
    assert load_pem_public_key(sh_pem.group(0).encode()).public_numbers() == numbers
    ps1 = (WEB / "install.ps1").read_text()
    modulus = re.search(r"<Modulus>([^<]+)</Modulus>", ps1).group(1)
    assert int.from_bytes(base64.b64decode(modulus), "big") == numbers.n
    assert ps1.count("<RSAKeyValue>") == 1  # one copy, used by the agent check and the isolated path


def test_the_windows_isolated_path_pins_its_image_and_closes_windows_off():
    ps1 = (WEB / "install.ps1").read_text()
    assert re.search(r"\$IsoRootfsSha256 = '[0-9A-F]{64}'", ps1)
    assert "/wsl/releases/24.04/20240423/" in ps1  # a dated release, not "current"
    conf = ps1[ps1.index("$wslConf = @'"):ps1.index("'@", ps1.index("$wslConf = @'"))]
    for line in ("[automount]\nenabled = false", "[interop]\nenabled = false", "appendWindowsPath = false",
                 "[boot]\nsystemd = true"):
        assert line in conf
    assert "networkingMode\\s*=\\s*mirrored" in ps1
    assert "--isolated --vm" in ps1
    # The install.sh piped into the distro is the one the signed manifest names.
    assert "install.sh does not match the signed manifest" in ps1


def test_the_macos_isolated_install_pins_ollama_and_sandboxes_engine_and_agent():
    sh = (WEB / "install.sh").read_text()
    mac = sh[sh.index("mac_install() {"):sh.index("\n}\n", sh.index("mac_install() {"))]
    assert 'OLLAMA_TEAM_ID=3MU9H2V9Y9' in sh and 'grep -qx "TeamIdentifier=$OLLAMA_TEAM_ID"' in mac
    assert "sudo" not in mac  # a user LaunchAgent, nothing system-wide
    for profile in ("engine.sb", "agent.sb"):
        body = mac[mac.index(f'cat > "$mac_root/{profile}" <<EOF'):]
        body = body[:body.index("\nEOF\n")]
        assert "(deny default)" in body and "(allow file-read* (subpath \"$HOME" not in body
        assert "/Users" not in body
    assert "-isolation</string><string>sandbox" in mac and "127.0.0.1:11435" in mac and "127.0.0.1:7842" in mac
    assert "launchctl bootout" in sh and "DYNAMIS_PURGE" in sh  # uninstall keeps only the key unless purged


def test_the_windows_isolated_install_is_a_hardened_service_and_wsl_only_on_request():
    ps1 = (WEB / "install.ps1").read_text()
    svc = ps1[ps1.index("function Invoke-IsolatedServiceInstall"):ps1.index("function Invoke-IsolatedUninstall")]
    assert "'sidtype', $SvcName, 'restricted'" in svc
    assert "'privs', $SvcName, 'SeChangeNotifyPrivilege/SeIncreaseWorkingSetPrivilege/SeCreateGlobalPrivilege'" in svc
    assert "-Service $SvcName -RemoteAddress $PrivateRanges" in svc and "-Action Block" in svc
    assert "$SvcOllamaSha256 = '8C07D3B7CDC20D8D5A5E129B44F2001E1BD55A06623C448DDCFA91673103F0A8'" in ps1
    assert "SERIALNUMBER=2713355" in ps1 and "CN=DigiCert G5 CS ECC SHA384 2021 CA1" in ps1
    assert "NT SERVICE\\$SvcName" in svc and "-isolation user" in svc and "SetAccessRuleProtection($true, $false)" in ps1
    assert "if ($Isolated -and $Wsl) { Invoke-IsolatedInstall; return }" in ps1
    assert "if ($Isolated) { Invoke-IsolatedServiceInstall; return }" in ps1
    for path in ("11434", "\\.ollama", "Programs\\Ollama"):  # the owner's own Ollama is never named by the service path
        assert path not in svc


def _service_sid(name: str) -> str:
    import hashlib
    import struct
    digest = hashlib.sha1(name.upper().encode("utf-16-le")).digest()
    return "S-1-5-80-" + "-".join(str(n) for n in struct.unpack("<5I", digest))


def test_the_windows_service_acls_name_no_account_so_a_russian_windows_installs_too():
    # 2026-12-13, the owner's Russian Windows: FileSystemAccessRule('BUILTIN\\Administrators', ...) threw
    # IdentityNotMappedException; the group is "Администраторы" there. Well-known SIDs resolve on every language.
    ps1 = (WEB / "install.ps1").read_text()
    for name in ("NT AUTHORITY\\", "BUILTIN\\", "'Administrators'", "Everyone", "'Users'"):
        assert name not in ps1
    acl = ps1[ps1.index("function Set-SvcFolderAcl"):ps1.index("function Get-SignedAgent")]
    assert "@('S-1-5-18', 'FullControl'), @('S-1-5-32-544', 'FullControl'), @($serviceSid, $serviceRights)" in acl
    assert "System.Security.Principal.SecurityIdentifier -ArgumentList $sid[0]" in acl
    assert "FileSystemAccessRule -ArgumentList $who," in acl
    assert "netsh" not in ps1  # nothing parses a localized tool's text
    assert "if ($LASTEXITCODE -ne 0)" in ps1[ps1.index("function Invoke-Sc"):ps1.index("function Get-ServiceSid")]
    assert re.search(r"[^\x00-\x7f]", ps1) is None  # irm in Windows PowerShell 5.1 may decode as Latin-1


def test_the_service_sid_is_computed_as_windows_does():
    # Windows' own SID for NT SERVICE\TrustedInstaller; the installer's derivation must give it.
    assert _service_sid("TrustedInstaller") == "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
    ps1 = (WEB / "install.ps1").read_text()
    fn = ps1[ps1.index("function Get-ServiceSid"):ps1.index("function Set-SvcFolderAcl")]
    assert "[Text.Encoding]::Unicode.GetBytes($name.ToUpperInvariant())" in fn and "ToUInt32($hash, 4 * $i)" in fn
    pwsh = shutil.which("pwsh")
    if pwsh:
        out = subprocess.run([pwsh, "-NoProfile", "-Command", fn + "\nGet-ServiceSid TrustedInstaller; Get-ServiceSid DynamisProvider"],
                             capture_output=True, text=True, check=True).stdout.split()
        assert out == [_service_sid("TrustedInstaller"), _service_sid("DynamisProvider")]


def test_a_half_installed_windows_service_never_starts_with_windows_and_a_rerun_finishes_it():
    ps1 = (WEB / "install.ps1").read_text()
    svc = ps1[ps1.index("function Invoke-IsolatedServiceInstall"):ps1.index("function Invoke-IsolatedUninstall")]
    # Created or reconfigured as manual start; automatic only after folders, environment and firewall rule are set.
    assert svc.count("'start=', 'auto'") == 1
    assert "'create', $SvcName, 'binPath=', $binPath, 'obj=', \"NT SERVICE\\$SvcName\", 'start=', 'demand'" in svc
    assert "'config', $SvcName, 'binPath=', $binPath, 'obj=', \"NT SERVICE\\$SvcName\", 'start=', 'demand'" in svc
    auto = svc.index("'start=', 'auto'")
    for step in ("Set-SvcFolderAcl $SvcRoot", "Name 'Environment'", "New-NetFirewallRule -Name $SvcRule"):
        assert svc.index(step) < auto
    assert auto < svc.index("Start-Service -Name $SvcName")
    # A rerun first takes automatic start away from what an earlier run left, and closes the folders before downloads.
    rerun = svc.index("Invoke-Sc @('config', $SvcName, 'start=', 'demand')")
    assert rerun < svc.index("Set-SvcFolderAcl") < svc.index("Get-SignedAgent")
    assert "if (-not (Test-Path -LiteralPath $ollamaExe))" in svc  # the 1.8 GB already downloaded is kept
    assert "$known -ne $svcSid" in svc  # Windows' own answer, where it gives one, must agree with the computed SID
    # The key kept by an uninstall goes back into a closed folder, not one every user can read.
    un = ps1[ps1.index("function Invoke-IsolatedServiceUninstall"):ps1.index("function Invoke-IsolatedServiceInstall")]
    assert un.index("Set-SvcFolderAcl (Join-Path $SvcRoot 'agent')") < un.index("WriteAllBytes($key, $kept)")


def test_the_windows_service_install_reads_the_provider_id_through_a_file():
    # The Windows agent is built -H=windowsgui: '& agent -id' gives PowerShell no output (empty ID on 2026-12-13).
    ps1 = (WEB / "install.ps1").read_text()
    svc = ps1[ps1.index("function Invoke-IsolatedServiceInstall"):ps1.index("function Invoke-IsolatedUninstall")]
    assert "& $agentExe -id" not in svc
    assert "Start-Process $agentExe -ArgumentList \"-id-file `\"$idPath`\"\" -Wait -PassThru" in svc
    assert svc.index("-id-file") < svc.index("DYNAMIS: isolated provider $provider runs")
    assert "-H=windowsgui" in (AGENT / "build.sh").read_text()


def test_every_isolated_engine_chats_with_the_agents_template_not_the_files():
    # Ollama 0.30+ may pick the GGUF's embedded chat template over the model's TEMPLATE; OLLAMA_GO_TEMPLATE=1 forces ours.
    sh = (WEB / "install.sh").read_text()
    ps1 = (WEB / "install.ps1").read_text()
    mac = sh[sh.index("mac_install() {"):sh.index("\n}\n", sh.index("mac_install() {"))]
    assert "<key>OLLAMA_GO_TEMPLATE</key><string>1</string>" in mac
    unit = sh[sh.index("ExecStart=$iso_root/ollama/bin/ollama serve"):]
    assert "Environment=OLLAMA_GO_TEMPLATE=1" in unit[:unit.index("DynamicUser=yes")]
    svc = ps1[ps1.index("function Invoke-IsolatedServiceInstall"):ps1.index("function Invoke-IsolatedUninstall")]
    assert "'OLLAMA_GO_TEMPLATE=1'" in svc
    assert "-panel" in mac  # the installer says how to open the isolated agent's panel


def _fake_launchd(tmp_path: Path, linger: int) -> tuple[Path, Path]:
    """A launchctl whose bootout returns while the job lingers for `linger` prints, as launchd did on 2026-12-13,
    and whose bootstrap fails with error 5 while the old job is still there."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    state = tmp_path / "jobs"
    state.mkdir()
    (bin_ / "launchctl").write_text(f"""#!/bin/sh
s={state}
case "$1" in
  print) f="$s/$(basename "$2")"; [ -f "$f" ] || exit 113
         n=$(cat "$f"); if [ "$n" = loaded ]; then exit 0; fi
         if [ "$n" -le 0 ]; then rm -f "$f"; exit 113; fi; echo $((n-1)) > "$f"; exit 0 ;;
  bootout) f="$s/$(basename "$2")"; [ -f "$f" ] && echo {linger} > "$f"; exit 0 ;;
  bootstrap) label=$(basename "$3" .plist); [ -f "$s/$label" ] && {{ echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; }}
             echo loaded > "$s/$label"; echo "$label" >> "$s/bootstrapped"; exit 0 ;;
esac
""")
    (bin_ / "launchctl").chmod(0o755)
    return bin_, state


def _mac_functions() -> str:
    sh = (WEB / "install.sh").read_text()
    start = sh.index("mac_unload() {")
    return sh[start:sh.index("\n}\n", sh.index("mac_load() {")) + 3]


def test_every_isolated_engine_waits_30_minutes_for_a_load():
    # Ollama gives up on a load after OLLAMA_LOAD_TIMEOUT (5 min by default) and leaves its llama-server loading on:
    # on a busy M4 three 9B loads ran at once, 6 GiB each (2026-12-14).
    sh = (WEB / "install.sh").read_text()
    ps1 = (WEB / "install.ps1").read_text()
    mac = sh[sh.index("mac_install() {"):sh.index("\n}\n", sh.index("mac_install() {"))]
    engine_plist = mac[mac.index(".engine.plist"):mac.index("</plist>", mac.index(".engine.plist"))]
    assert "<key>OLLAMA_LOAD_TIMEOUT</key><string>30m</string>" in engine_plist
    unit = sh[sh.index("ExecStart=$iso_root/ollama/bin/ollama serve"):]
    assert "Environment=OLLAMA_LOAD_TIMEOUT=30m" in unit[:unit.index("DynamicUser=yes")]
    svc = ps1[ps1.index("function Invoke-IsolatedServiceInstall"):ps1.index("function Invoke-IsolatedUninstall")]
    assert "'OLLAMA_LOAD_TIMEOUT=30m'" in svc  # the agent starts ollama.exe with the service's environment


def test_a_macos_rerun_waits_for_launchd_to_drop_the_old_job(tmp_path):
    bin_, state = _fake_launchd(tmp_path, linger=3)
    (state / "dev.modelmarket.dynamis.isolated.engine").write_text("loaded")
    plist = tmp_path / "dev.modelmarket.dynamis.isolated.engine.plist"
    plist.write_text("<plist/>")
    env = {"PATH": f"{bin_}:/usr/bin:/bin"}
    # The 0.2.5 installer's sequence fails exactly as on the owner's Mac.
    old = subprocess.run(["sh", "-c", f'launchctl bootout "gui/1/dev.modelmarket.dynamis.isolated.engine"; '
                                      f'launchctl bootstrap gui/1 "{plist}"'], env=env, capture_output=True, text=True)
    assert old.returncode == 5 and "Input/output error" in old.stderr
    (state / "dev.modelmarket.dynamis.isolated.engine").write_text("loaded")
    new = subprocess.run(["sh", "-ec", "set -u\n" + _mac_functions() +
                          f'mac_load dev.modelmarket.dynamis.isolated.engine "{plist}"'],
                         env=env, capture_output=True, text=True)
    assert new.returncode == 0, new.stderr
    assert (state / "bootstrapped").read_text().split() == ["dev.modelmarket.dynamis.isolated.engine"]


def test_a_macos_rerun_takes_its_own_agents_panel_port_for_its_own(tmp_path):
    bin_, state = _fake_launchd(tmp_path, linger=0)
    (bin_ / "lsof").write_text('#!/bin/sh\ncase "$*" in *7842*) echo "dynamis-a 1 alex 11u IPv4 TCP 127.0.0.1:7842 (LISTEN)";; esac\n')
    (bin_ / "lsof").chmod(0o755)
    sh = (WEB / "install.sh").read_text()
    start = sh.index("  for p in 11435:engine 7842:agent; do")
    check = sh[start:sh.index("\n  done\n", start) + 8]
    run = ["sh", "-ec", "mac_label=dev.modelmarket.dynamis.isolated\n" + check + "echo free"]
    env = {"PATH": f"{bin_}:/usr/bin:/bin"}
    # Only our agent is loaded (the engine job is gone): its port is ours, not a stranger's.
    (state / "dev.modelmarket.dynamis.isolated.agent").write_text("loaded")
    assert subprocess.run(run, env=env, capture_output=True, text=True).stdout.strip() == "free"
    # No job of ours loaded: the port belongs to another program.
    (state / "dev.modelmarket.dynamis.isolated.agent").unlink()
    r = subprocess.run(run, env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "port 7842 on this Mac is taken by another program" in r.stdout


def test_every_isolated_install_puts_its_panel_on_7842_and_says_how_to_open_it(tmp_path):
    # Linux (and the WSL distro, which runs the same units): 7842, so an ordinary agent here keeps 7841.
    agent = _units(tmp_path)["dynamis-agent.service"]
    assert "DYNAMIS_PANEL_ADDR=127.0.0.1:7842" in agent["Environment"]
    sh = (WEB / "install.sh").read_text()
    assert "sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 $iso_root/bin/dynamis-agent -panel" in sh
    assert "DYNAMIS_HOME=$mac_root/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 $mac_root/bin/dynamis-agent -panel" in sh
    ps1 = (WEB / "install.ps1").read_text()
    svc = ps1[ps1.index("function Invoke-IsolatedServiceInstall"):ps1.index("function Invoke-IsolatedUninstall")]
    assert "$env:DYNAMIS_PANEL_ADDR=''127.0.0.1:7842''" in svc and "-panel' -f $SvcRoot, $agentExe" in svc
    assert "DYNAMIS_PANEL_ADDR=127.0.0.1:7842 /opt/dynamis/bin/dynamis-agent -panel" in ps1  # the WSL path
