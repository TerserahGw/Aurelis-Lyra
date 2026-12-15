"""Mirror an approved, public Stable release without rebuilding or replacing assets."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import tomllib

SOURCE = "TerserahGw/levimusic-android"
DEST = "TerserahGw/Aurelis-Lyra"
ROOT = Path(__file__).resolve().parents[1]

def run(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()

def api(path):
    return json.loads(run("gh", "api", path))

def releases(repo):
    return api(f"repos/{repo}/releases?per_page=100")

def wait_release(tag, release_id=None):
    for attempt in range(8):
        if release_id is not None:
            try:
                return api(f"repos/{DEST}/releases/{release_id}")
            except subprocess.CalledProcessError:
                pass
        else:
            match = next((r for r in releases(DEST) if r["tag_name"] == tag), None)
            if match is not None:
                return match
        time.sleep(2 ** min(attempt, 4))
    raise RuntimeError(f"Release {tag} was not visible after creation")

def version_key(tag):
    if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        return tuple(map(int, tag[1:].split(".")))
    return None

def assets_by_name(release):
    return {a["name"]: a for a in release["assets"]}

def download(repo, tag, name, directory):
    run("gh", "release", "download", tag, "--repo", repo,
        "--pattern", name, "--dir", str(directory))
    return directory / name

def verify_file(path, asset):
    digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    if path.stat().st_size != asset["size"] or digest != asset.get("digest"):
        raise RuntimeError(f"Size or SHA-256 mismatch: {path.name}")
    return digest

def public_file(path, tag):
    return subprocess.check_output([
        "curl", "--fail", "--silent", "--show-error", "--location",
        "--retry", "3", f"https://raw.githubusercontent.com/{SOURCE}/{tag}/{path}"
    ])

def get_metadata(tag):
    try:
        return public_file("metadata/levimc.toml", tag)
    except subprocess.CalledProcessError:
        return public_file("lip.toml", tag)

def main():
    src = api(f"repos/{SOURCE}/releases/latest")
    tag = src["tag_name"]
    if tag == "v1.9.4":
        # Only mirror the corrected, user-approved 1.9.4 build.
        approved = {
            "Aurelis-Lyra-1.9.4-arm64-v8a.levipack": "sha256:082c98abf2364c4b142cb7a275d02865f22b8daf0f568b10f60f9b6c9fe1b400",
            "Aurelis-Lyra-1.9.4-arm64-v8a.mcmod": "sha256:02678944a5b32ce418bed1232ec546305905fb58a12df47721a903b17b9933f4",
        }
        if any(assets_by_name(src).get(name, {}).get("digest") != digest for name, digest in approved.items()):
            raise RuntimeError("Unapproved 1.9.4 package; refusing to mirror")
    key = version_key(tag)
    if src["draft"] or src["prerelease"] or key is None:
        raise RuntimeError("Latest source release is not Stable")
    version = tag[1:]
    names = [f"Aurelis-Lyra-{version}-arm64-v8a.{ext}" for ext in ("levipack", "mcmod")]
    expected = assets_by_name(src)
    for name in names:
        if name not in expected or not re.fullmatch(r"sha256:[a-f0-9]{64}", expected[name].get("digest") or ""):
            raise RuntimeError(f"Missing release asset or SHA-256: {name}")
    existing = releases(DEST)
    if any(not r["draft"] and not r["prerelease"] and version_key(r["tag_name"]) and
           version_key(r["tag_name"]) > key for r in existing):
        raise RuntimeError("Refusing to downgrade public releases")
    matches = [r for r in existing if r["tag_name"] == tag]
    if len(matches) > 1:
        raise RuntimeError("Duplicate release tag")
    dst = matches[0] if matches else None

    def verify_remote(release):
        actual = assets_by_name(release)
        for name in names:
            if name not in actual or any(actual[name].get(k) != expected[name].get(k) for k in ("size", "digest")):
                raise RuntimeError(f"Destination asset mismatch: {name}")

    if dst and not dst["draft"]:
        if dst["prerelease"]:
            raise RuntimeError("Unexpected prerelease on destination")
        verify_remote(dst)
        print(f"{tag} already published; verified asset digests")
        return

    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        for name in names:
            verify_file(download(SOURCE, tag, name, directory), expected[name])
        metadata = get_metadata(tag).decode("utf-8").replace(SOURCE, DEST)
        # Keep the public catalogue consistent with dependency-free Android mods.
        # The source package retains its own compatibility checks.
        metadata = re.sub(r'(?m)^"github\.com/LiteLDev/minecraft"\s*=\s*[^\n]*\n', "", metadata)
        metadata = re.sub(r'(?m)^\[variants\.""\.deps\][ \t]*\n(?:[ \t]*\n)*(?=\[|\Z)', "", metadata)
        doc = tomllib.loads(metadata)
        entry, = doc["variants"][""]
        asset, = entry["assets"]
        if "github.com/LiteLDev/minecraft" in entry.get("deps", {}):
            raise RuntimeError("Public catalogue must not declare Minecraft dependency")
        if not (doc["format"] == 4 and doc["id"] == f"github.com/{DEST}" and
                doc["version"] == version and entry["side"] == "client" and
                entry["platform"] == "android-arm64" and asset["type"] == "mcmod"):
            raise RuntimeError("Invalid distribution metadata")
        expected_url = f"https://github.com/{DEST}/releases/download/{tag}/{names[1]}"
        if asset["urls"][0].replace("{{version}}", version) != expected_url:
            raise RuntimeError("Invalid distribution download URL")
        if doc["info"]["logo"].replace("{{version}}", version) != f"https://raw.githubusercontent.com/{DEST}/{tag}/assets/icon.jpg":
            raise RuntimeError("Invalid distribution logo URL")
        (ROOT / "lip.toml").write_text(metadata, encoding="utf-8")
        (ROOT / "assets").mkdir(exist_ok=True)
        (ROOT / "assets/icon.jpg").write_bytes(public_file("assets/icon.jpg", tag))
        (ROOT / "LICENSE").write_bytes(public_file("LICENSE", tag))
        notes = (src.get("body") or "") + f"\n\n## Corresponding source\n[Source code at {tag}](https://github.com/{SOURCE}/tree/{tag}) · [Original build release](https://github.com/{SOURCE}/releases/tag/{tag})\n\n"
        notes += "\n".join(f"- SHA-256 `{name}`: `{expected[name]['digest'][7:]}`" for name in names) + "\n"
        (ROOT / "release-notes").mkdir(exist_ok=True)
        (ROOT / f"release-notes/{tag}.md").write_text(notes, encoding="utf-8")
        run("git", "config", "user.name", "github-actions[bot]")
        run("git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        run("git", "add", "lip.toml", "assets/icon.jpg", "LICENSE", f"release-notes/{tag}.md")
        if run("git", "diff", "--cached", "--name-only"):
            run("git", "commit", "-m", f"Prepare Stable {tag} distribution")
            run("git", "push", "origin", "HEAD:main")
        sha = run("git", "rev-parse", "HEAD")
        if not dst:
            run("gh", "release", "create", tag, "--repo", DEST, "--draft",
                "--target", sha, "--title", f"Aurelis Lyra {version} Stable",
                "--notes-file", str(ROOT / f"release-notes/{tag}.md"))
            dst = wait_release(tag)
        elif dst["target_commitish"] != sha:
            # A previous run may already have prepared an immutable release commit.
            # Confirm that its metadata is identical before resuming the draft.
            draft_meta = run("gh", "api", f"repos/{DEST}/contents/lip.toml?ref={dst['target_commitish']}", "--jq", ".content")
            import base64
            if base64.b64decode(draft_meta).decode("utf-8") != metadata:
                raise RuntimeError("Draft target metadata mismatch")
        actual = assets_by_name(dst)
        for name in names:
            if name in actual:
                if any(actual[name].get(k) != expected[name].get(k) for k in ("size", "digest")):
                    raise RuntimeError(f"Refusing to overwrite existing asset: {name}")
            else:
                run("gh", "release", "upload", tag, str(directory / name), "--repo", DEST)
        dst = wait_release(tag, dst["id"])
        verify_remote(dst)
        run("gh", "release", "edit", tag, "--repo", DEST, "--draft=false", "--latest")
        verify_remote(api(f"repos/{DEST}/releases/tags/{tag}"))
        print(f"Published and verified {tag}")

if __name__ == "__main__":
    main()
