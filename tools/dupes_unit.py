"""Duplicate finder checks.   python tools/dupes_unit.py"""
import os, shutil, sys, tempfile, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dw_dupes  # noqa: E402

fails = 0


def check(c, what):
    global fails
    print(("ok   " if c else "FAIL ") + what)
    fails += 0 if c else 1


class App:
    def info(self, m): pass


t = tempfile.mkdtemp(prefix="dwdup-")
try:
    os.makedirs(os.path.join(t, "a", "b"))
    big = os.urandom(300_000)
    for rel in ("a/one.bin", "a/b/two.bin", "three.bin"):
        open(os.path.join(t, rel), "wb").write(big)
    open(os.path.join(t, "a", "samehead.bin"), "wb").write(big[:200_000] + os.urandom(100_000))     # same size + head, other tail
    open(os.path.join(t, "small1.txt"), "w").write("x" * 10)
    open(os.path.join(t, "small2.txt"), "w").write("x" * 10)
    os.link(os.path.join(t, "three.bin"), os.path.join(t, "hardlink.bin"))
    other = os.urandom(150_000)
    open(os.path.join(t, "p.dat"), "wb").write(other)
    open(os.path.join(t, "a", "q.dat"), "wb").write(other)
    st = {"files": 0, "hashed": 0}
    g = dw_dupes.find(t, 1000, st, threading.Event())
    check(len(g) == 2 and len(g[0]["files"]) == 3 and g[0]["size"] == 300_000 and len(g[1]["files"]) == 2, f"two groups, largest saving first ({[(x['size'], len(x['files'])) for x in g]})")
    names = {os.path.basename(f["path"]) for f in g[0]["files"]}
    check("samehead.bin" not in names, "same size and same start but different contents is not a duplicate")
    check(not ({"hardlink.bin", "three.bin"} <= names), "a hard link is the same file, not a copy")
    check(not any("small" in f["path"] for x in g for f in x["files"]), "files under the minimum size are left out")
    d = dw_dupes.Dupes(App())
    d.groups, d.root = g, t
    try:
        d.delete([f["path"] for f in g[1]["files"]])
        check(False, "deleting every copy is refused")
    except RuntimeError:
        check(True, "deleting every copy is refused")
    try:
        d.delete([os.path.join(t, "small1.txt")])
        check(False, "a file that is not in the list is refused")
    except RuntimeError:
        check(True, "a file that is not in the list is refused")
    import dw_space
    gone = []
    dw_space.trash = lambda p: (gone.append(p), os.remove(p))
    r = d.delete([g[1]["files"][1]["path"]])
    check(r["ok"] and r["freed"] == 150_000 and len(d.groups) == 1 and not os.path.exists(gone[0]), "one copy removed, the group is resolved")
finally:
    shutil.rmtree(t, ignore_errors=True)
print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
