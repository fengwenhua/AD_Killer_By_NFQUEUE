#!/usr/bin/env python3
"""Real CLI publishing tests; root only inside a disposable Linux container."""
import gzip
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from job_status import read_job_state
import shutil
import subprocess
import sys
import threading
import time


DATA = Path("/data/adb/AD_Killer_By_NFQUEUE")
BINARY = sys.argv[1]
HAGEZI = "builtin:hagezi-pro-minus-fake"
FULL_PRO = "builtin:hagezi-pro"
FIXTURES = {
    "/adguard": b"||ads.example.com^\n@@||safe.example.com^\n||ads.example.com^\n",
    "/prefix-mask": b"||ads.example.com^\n||adservice.google.\n@@||allow.example.\n",
    "/hosts": b"0.0.0.0 tracker.example.org\n",
    "/empty": b"",
    "/html": b"<!doctype html><html><body>Error</body></html>",
    "/bad-gzip": b"\x1f\x8b\x08\x00corrupt",
}
SLOW_STARTED = threading.Event()
SLOW_RELEASE = threading.Event()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/slow":
            SLOW_STARTED.set()
            SLOW_RELEASE.wait(10)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(FIXTURES["/hosts"])
            return
        self.send_response(200 if self.path in FIXTURES else 404)
        self.end_headers()
        self.wfile.write(FIXTURES.get(self.path, b"not found"))


def command(*args, success=True):
    result = subprocess.run([BINARY, *args], text=True, capture_output=True, timeout=20)
    assert (result.returncode == 0) == success, (args, result.stdout, result.stderr)
    return result.stdout


def main():
    assert sys.platform == "linux" and os.geteuid() == 0
    assert not DATA.exists(), "refusing existing module data"
    DATA.parent.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        command("--install")
        # This fixture changes HTTP content on every click to exercise publishing/GC.
        command("--sync-options", "10", "0", "0")
        defaults = json.loads(command("--sources-list"))
        recipe_count=sum(line.startswith('RULE_SOURCE(') for line in (Path(__file__).resolve().parents[2]/'src/rule_recipe.inc').read_text().splitlines())
        assert len(defaults["sources"]) == recipe_count + 1
        ordinary = [s for s in defaults["sources"] if not s["locked"]]
        special = [s for s in defaults["sources"] if s["locked"]]
        assert len(ordinary) == recipe_count and all(s["enabled"] for s in ordinary)
        assert all(s['name'] for s in ordinary), 'known recipe names must reach source cards'
        assert not any(s['url']=='https://adrules.top/adrules.txt' for s in ordinary)
        assert len(special) == 1 and special[0]["url"] == FULL_PRO and special[0]["enabled"]
        assert len(special[0]["dependencies"]) == 1
        assert {p['url'] for p in special[0]['profiles']} == {HAGEZI, FULL_PRO}
        assert all("hagezi" not in s["url"].lower() or "light" in s["url"].lower() for s in ordinary)
        config=DATA/'state.conf'
        config.write_text(''.join(line for line in config.read_text().splitlines(keepends=True) if not line.startswith('source_defaults_version=')))
        sources_file=DATA/'update_sources.txt'
        sources_file.write_text('# mine\nhttps://example.org/user\n# disabled: https://example.org/off\nhttps://adrules.top/adrules.txt\n# disabled: '+HAGEZI+'\n')
        command('--install')
        migrated_text = sources_file.read_text()
        assert migrated_text.startswith('# mine\nhttps://example.org/user\n# disabled: https://example.org/off\n')
        assert 'https://adrules.top/adrules.txt' not in migrated_text
        assert 'https://adrules.top/dns.txt' in migrated_text
        assert 'https://anti-ad.net/domains.txt' in migrated_text
        assert migrated_text.count(HAGEZI+'\n') == 1 and '# disabled: '+HAGEZI in migrated_text
        sources_file.write_text('# mine\nhttps://example.org/user\n# disabled: '+HAGEZI+'\n')
        command('--install')
        assert '# disabled: '+HAGEZI in sources_file.read_text(), 'later manual builtin opt-out must survive reinstall'
        # Known v1 installations retain explicit choices and stay within editor
        # limits, even if a hand-edited file has no trailing newline.
        def marker(value):
            config.write_text(''.join(line for line in config.read_text().splitlines(keepends=True)
                                      if not line.startswith('source_defaults_version=')) + 'source_defaults_version=' + value + '\n')
        marker('1')
        full = ''.join(f'https://example.org/{i}\n' for i in range(64)).rstrip('\n')
        sources_file.write_text(full)
        command('--install')
        migrated = json.loads(command('--sources-list'))['sources']
        assert len([s for s in migrated if not s['locked']]) == 64
        assert migrated[-1]['url'] == HAGEZI and not migrated[-1]['enabled']
        assert sources_file.read_text().startswith(full + '\n')
        # Migration completion is one-time; future schema markers cannot be
        # downgraded or used to reset a deliberately selected legacy template.
        marker('4')
        sources_file.write_text('# custom\n# disabled: '+HAGEZI+'\n')
        saved = sources_file.read_bytes(); command('--install')
        assert sources_file.read_bytes() == saved and 'source_defaults_version=4\n' in config.read_text()
        marker('1')
        sources_file.write_text('https://example.org/dup\nhttps://example.org/dup\n')
        saved = sources_file.read_bytes(); before_config = config.read_bytes()
        command('--install', success=False)
        assert sources_file.read_bytes() == saved and config.read_bytes() == before_config
        sources_file.write_text('# custom\nhttps://example.org/last-good\n# disabled: '+HAGEZI+'\n')
        command('--install')

        # Exact old defaults upgrade, but edited lists and pause state survive.
        marker('1')
        (DATA / "update_sources.txt").write_text(
            "# 每行一个规则源 URL,支持 Hosts / AdGuard / gzip(.gz)\n"
            "# 以下为默认源,可自行增删\n"
            "https://anti-ad.net/easylist.txt\n"
            "https://adguardteam.github.io/AdGuardSDNSFilter/Filters/filter.txt\n")
        before_config = (DATA / "state.conf").read_text().replace('source_defaults_version=1\n', 'source_defaults_version=3\n')
        command("--install")
        assert len(json.loads(command("--sources-list"))["sources"]) == recipe_count + 1
        historical_builtin = next(s for s in json.loads(command('--sources-list'))['sources'] if s['locked'])
        assert historical_builtin['url'] == HAGEZI and not historical_builtin['enabled'], 'historical missing builtin must not gain enabled full Pro'
        assert (DATA / "state.conf").read_text() == before_config
        (DATA / "update_sources.txt").write_text("# custom\nhttps://example.org/user\n")
        command("--install")
        assert (DATA / "update_sources.txt").read_text() == "# custom\nhttps://example.org/user\n"
        def save_sources(text, success=True):
            result = subprocess.run([BINARY, "--sources-save"], input=text, text=True,
                                    capture_output=True, timeout=20)
            assert (result.returncode == 0) == success, result.stderr
            return result

        original_sources = (DATA / "update_sources.txt").read_bytes()
        for invalid in ("file:///etc/passwd\n", "https://x.example/a\nhttps://x.example/a\n",
                        "# disabled: https://user:pass@example.org/a\n"):
            save_sources(invalid, success=False)
            assert (DATA / "update_sources.txt").read_bytes() == original_sources

        # The immutable recipe is always restored, including when an older UI
        # omits it on save; enabling/disabling still persists normally.
        for enabled in (True, False):
            save_sources(("" if enabled else "# disabled: ") + HAGEZI + "\n")
            configured = json.loads(command("--sources-list"))["sources"]
            assert len(configured) == 1 and configured[0]["locked"] and configured[0]["enabled"] is enabled
            save_sources("https://example.org/ordinary\n")
            configured = json.loads(command("--sources-list"))["sources"]
            assert configured[-1]["url"] == HAGEZI and configured[-1]["enabled"] is enabled
        protected_config = (DATA / "update_sources.txt").read_bytes()
        save_sources("builtin:hagezi-edited\n", success=False)
        assert (DATA / "update_sources.txt").read_bytes() == protected_config

        def wait_job(started):
            for _ in range(100):
                result = read_job_state(BINARY, started["job_id"])
                if result["status"] not in ("running", "unverified"):
                    return result
                time.sleep(0.05)
            raise AssertionError("job did not finish")

        def sources(*paths):
            (DATA / "update_sources.txt").write_text("".join(
                f"http://127.0.0.1:{server.server_port}{path}\n" for path in paths))

        for paths, counts in ((("/adguard",), (1, 1)), (("/hosts",), (1, 0)),
                              (("/adguard", "/hosts"), (2, 1))):
            sources(*paths)
            command("--update")
            generation = (DATA / "rules.current").read_text().strip()
            base = DATA / "rulesets" / generation
            for name in ("hosts_rules.gz", "adguard_rules.gz"):
                assert gzip.decompress((base / name).read_bytes()).startswith(b"# AD_Killer_By_NFQUEUE")
            stats = dict(line.split("=", 1) for line in
                         (DATA / "available_rule_stats.conf").read_text().splitlines())
            assert (int(stats["black"]), int(stats["white"])) == counts, stats
            assert not (DATA / "daemon.pid").exists(), "updating started an engine"
            assert not (DATA / "rule_stats.conf").exists(), "sync overwrote active-rule counters without an engine ACK"
            summary = dict(line.split("=", 1) for line in
                           (DATA / "source_stats.conf").read_text().split("\n[source_0]")[0].splitlines())
            assert int(summary["unique_total"]) == sum(counts)
            assert int(summary["duplicate_lines"]) == (1 if "/adguard" in paths else 0)
            assert summary["generation"] == generation

        # Disabled source must survive restart and never be downloaded.
        prefix = f"http://127.0.0.1:{server.server_port}"
        save_sources(f"{prefix}/prefix-mask\n# disabled: {prefix}/404\n")
        configured = json.loads(command("--sources-list"))["sources"]
        assert len(configured) == 3 and not configured[1]["enabled"] and configured[2]["locked"]
        command("--update")
        report = (DATA / "source_stats.conf").read_text()
        assert "source_count=1\n" in report and "filtered_lines=2\n" in report
        assert "unique_total=1\n" in report

        # Testing good/bad/disabled/unsaved URLs must not touch published data,
        # source settings, counters, boot policy, or daemon state.
        protected = ["rules.current", "source_stats.conf", "available_rule_stats.conf",
                     "state.conf", "update_sources.txt", "apply.state"]
        snapshot = {p: (DATA / p).read_bytes() for p in protected}
        html_preview = json.loads(command("--source-preview", prefix + "/html"))
        assert html_preview["status"] == "ok" and html_preview["previews"][0]["text"].startswith("<!doctype html>")
        for path, status in (("/hosts", "success"), ("/html", "failed"), ("/404", "failed")):
            started = json.loads(command("--source-test", prefix + path).splitlines()[-1])
            assert wait_job(started)["status"] == status
            assert {p: (DATA / p).read_bytes() for p in protected} == snapshot
            log = (DATA / "update_jobs" / f"update-{started['job_id']}.log").read_text()
            assert "仅测试下载和解析" in log
            if path == "/html":
                assert "来源内容拒绝" in log and "html_content" in log
            if path == "/404":
                assert "来源下载失败" in log and "HTTP 状态码 404" in log, log
            assert not (DATA / "daemon.pid").exists()
        command("--source-test", "file:///etc/passwd", success=False)

        started = json.loads(command("--source-test", prefix + "/slow").splitlines()[-1])
        assert SLOW_STARTED.wait(5)
        try:
            save_sources("https://example.org/concurrent\n", success=False)
            command("--install", success=False)
            command("--update", success=False)
            assert {p: (DATA / p).read_bytes() for p in protected} == snapshot
        finally:
            SLOW_RELEASE.set()
        assert wait_job(started)["status"] == "success"
        assert {p: (DATA / p).read_bytes() for p in protected} == snapshot

        save_sources("")
        command("--update", success=False)
        assert (DATA / "rules.current").read_bytes() == snapshot["rules.current"]

        manifest = (DATA / "rules.current").read_bytes()
        for path in ("/empty", "/html", "/bad-gzip", "/404"):
            sources(path)
            command("--update", success=False)
            assert (DATA / "rules.current").read_bytes() == manifest
            assert not list((DATA / "rulesets").glob(".staging-*"))

        sources("/adguard", "/404")
        started = json.loads(command("--update-start").splitlines()[-1])
        assert started["status"] == "started"
        for _ in range(100):
            result = read_job_state(BINARY, started["job_id"])
            if result["status"] not in ("running", "unverified"):
                break
            time.sleep(0.05)
        assert result["status"] == "failed" and result["exit_code"] != 0, result
        assert (DATA / "rules.current").read_bytes() == manifest
        assert "publish_status=incomplete_sources" in (DATA / "source_stats.conf").read_text()
        report = (DATA / "source_stats.conf").read_text()
        assert "accepted_sources=1\n" in report and "rejected_sources=1\n" in report
        assert "generation=" not in report, "failed sync must not claim a new publication"
        assert f"job_id={started['job_id']}\n" in report
        sections = report.split("\n[source_")[1:]
        assert len(sections) == 2
        for section in sections:
            fields = dict(line.split("=", 1) for line in section.splitlines() if "=" in line)
            assert int(fields["checked_at"]) > 0
        assert not (DATA / "daemon.pid").exists()
        sources("/adguard")
        command("--update")
        assert "duplicate_lines=1\n" in (DATA / "source_stats.conf").read_text()
        # Real CLI GC, not only the bundle helper: unchanged input reuses a
        # generation; a reader that captured old paths survives 100 changes.
        before = (DATA / "rules.current").read_bytes()
        rollback = (DATA / "rules.current.previous").read_bytes()
        directories = set((DATA / "rulesets").iterdir())
        command("--update")
        assert (DATA / "rules.current").read_bytes() == before
        assert (DATA / "rules.current.previous").read_bytes() == rollback
        assert set((DATA / "rulesets").iterdir()) == directories
        held = DATA / "rulesets" / before.decode().strip()
        lease = os.open(held, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(lease, fcntl.LOCK_SH)
        old_content = {name: (held / name).read_bytes() for name in ("hosts_rules.gz", "adguard_rules.gz")}
        try:
            sources("/changing")
            previous = before.decode().strip()
            for index in range(100):
                FIXTURES["/changing"] = f"0.0.0.0 change-{index}.example.org\n".encode()
                command("--update")
                current = (DATA / "rules.current").read_text().strip()
                assert current != previous
                assert (DATA / "rules.current.previous").read_text().strip() == previous
                assert len(list((DATA / "rulesets").iterdir())) <= 4
                assert {name: (held / name).read_bytes() for name in old_content} == old_content
                active = DATA / "rulesets" / current
                assert f"change-{index}.example.org".encode() in gzip.decompress((active / "hosts_rules.gz").read_bytes())
                previous = current
        finally:
            os.close(lease)
        cache = DATA / 'source_cache'
        cached = [path for path in cache.iterdir() if path.is_dir()]
        manifests = list(cache.glob('*.current'))
        assert len(cached) == len(manifests) <= 65
        assert sum(path.stat().st_size for entry in cached for path in entry.glob('body-*')) <= 256 * 1024 * 1024
        assert not list(cache.glob('.new-*')) and not (DATA / 'source_staging').exists()
        print("real update AdGuard-only/Hosts-only/mixed, paused counters, bad-source "
              "preservation, asynchronous jobs, unchanged reuse and 100-generation pinned-reader GC passed")
    finally:
        SLOW_RELEASE.set()
        server.shutdown()
        server.server_close()
        worker.join()
        if DATA.exists():
            shutil.rmtree(DATA)


if __name__ == "__main__":
    main()
