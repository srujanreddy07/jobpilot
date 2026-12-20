import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("privacy_check", Path(__file__).parent.parent / "scripts" / "privacy_check.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


def hits(line):
    out = []
    for name, rx in pc.RULES:
        for m in rx.finditer(line):
            if name == "email" and pc.EMAIL_OK.search(m.group(0)):
                continue
            if name == "phone" and "555" in (m.group(1), m.group(2)):
                continue
            out.append(name)
    return out


def test_catches_real_leaks():
    assert hits("contact: jane.doe@gmail.com") == ["email"]  # privacy-ok: planted test value
    assert hits("call (512) 867-5309") == ["phone"]  # privacy-ok: planted test value
    assert hits("path /Users/janedoe/jobpilot-data") == ["home path"]  # privacy-ok: planted test value
    assert hits("key = sk-ant-api03-abcdefghijklmnop") == ["secret"]  # privacy-ok: planted test value
    assert pc.PERSONAL_FILES.search("profile.yml") and pc.PERSONAL_FILES.search("data/jobpilot.db")


def test_allows_placeholders():
    assert hits("alex@example.com +1 555 010 0000") == []
    assert hits("https://job-boards.greenhouse.io/vercel/jobs/6288853004") == []
    assert hits("Co-Authored-By: Claude <noreply@anthropic.com>") == []


def test_repo_is_clean():
    assert pc.scan() == []
