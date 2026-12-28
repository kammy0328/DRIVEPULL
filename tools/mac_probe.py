"""맥에서만 알 수 있는 것들을 재 본다 (조사용)."""
import ctypes, errno, fcntl, os, plistlib, shutil, subprocess, sys, tempfile, time
def sh(*a, **k):
    r = subprocess.run(a, capture_output=True, text=True, **k); return r.returncode, (r.stdout + r.stderr).strip()
print("==", sys.version, os.uname())
class Statfs(ctypes.Structure):
    _fields_ = [("bsize", ctypes.c_uint32), ("iosize", ctypes.c_int32), ("blocks", ctypes.c_uint64), ("bfree", ctypes.c_uint64), ("bavail", ctypes.c_uint64), ("files", ctypes.c_uint64), ("ffree", ctypes.c_uint64), ("fsid", ctypes.c_int32 * 2), ("owner", ctypes.c_uint32), ("type", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("sub", ctypes.c_uint32), ("fstype", ctypes.c_char * 16), ("on", ctypes.c_char * 1024), ("frm", ctypes.c_char * 1024), ("ext", ctypes.c_uint32), ("res", ctypes.c_uint32 * 7)]
libc = ctypes.CDLL(None, use_errno=True)
def mounts():
    try: fn = getattr(libc, "getfsstat$INODE64")
    except AttributeError: fn = libc.getfsstat
    n = fn(None, 0, 2); buf = (Statfs * (n + 8))(); n = fn(buf, ctypes.sizeof(buf), 2)
    return [(b.on.decode(), b.fstype.decode(), bool(b.flags & 0x1000), b.frm.decode()) for b in buf[:n]]
print("statfs size", ctypes.sizeof(Statfs)); [print("  ", m) for m in mounts()]
work = tempfile.mkdtemp()
def rename_excl(a, b):
    r = libc.renamex_np(os.fsencode(a), os.fsencode(b), 4); return "ok" if r == 0 else errno.errorcode.get(ctypes.get_errno())
def names(d):
    for label, ch in (("한글", "가"), ("영문", "a"), ("이모지", "🎬")):
        best = 0
        for n in range(1, 300):
            p = os.path.join(d, ch * n)
            try: open(p, "w").close(); os.remove(p); best = n
            except OSError as e: err = errno.errorcode.get(e.errno, e.errno); break
        else: err = "-"
        print(f"   이름 한도 {label}: {best}자 ({len((ch*best).encode())}바이트) 다음은 {err}")
def fs(d, label, big=2 << 30):
    print(f"-- {label} {d}")
    m = max((m for m in mounts() if (d + "/").startswith(m[0].rstrip("/") + "/")), key=lambda m: len(m[0])); print("   ", m)
    names(d)
    p = os.path.join(d, "big")
    t = time.time(); f = open(p, "wb"); f.truncate(big); f.close(); t1 = time.time() - t
    st = os.stat(p); fd = os.open(p, os.O_RDWR)
    t = time.time(); os.lseek(fd, big - (1 << 20), 0); w = os.write(fd, b"x" * (1 << 20)); t2 = time.time() - t
    out = []
    for name, op in (("BARRIER", 85), ("FULL", 51), ("fsync", None)):
        os.lseek(fd, 1 << 20, 0); os.write(fd, os.urandom(1 << 20)); t = time.time()
        try: fcntl.fcntl(fd, op) if op else os.fsync(fd); r = "ok"
        except OSError as e: r = errno.errorcode.get(e.errno)
        out.append(f"{name} {r} {1000*(time.time()-t):.1f}ms")
    os.close(fd); st2 = os.stat(p); print(f"   {big>>20}MB 늘리기 {t1:.2f}초, 끝에 쓰기 {t2:.2f}초, 차지 {st.st_blocks*512>>20}->{st2.st_blocks*512>>20}MB,", ", ".join(out)); os.remove(p)
    a, b = os.path.join(d, "a.mov"), os.path.join(d, "b.mov"); open(a, "w").write("1"); open(b, "w").write("2")
    print("   renamex 있는 이름:", rename_excl(a, b), "| 없는 이름:", rename_excl(a, os.path.join(d, "c.mov")), "| 대소문자 구분:", not os.path.exists(os.path.join(d, "B.MOV")))
    import unicodedata as u
    n = u.normalize("NFD", "촬영.txt"); open(os.path.join(d, n), "w").close(); got = [x for x in os.listdir(d) if x.endswith(".txt")][0]
    print("   NFD 로 만든 이름은", "NFC" if got == u.normalize("NFC", got) else "NFD", "로 저장, NFC 로 열기:", os.path.exists(os.path.join(d, u.normalize("NFC", "촬영.txt"))))
def gone(d, unmount):
    """받는 중에 드라이브가 사라지면 어떤 오류가 오는지"""
    p = os.path.join(d, "live"); fd = os.open(p, os.O_RDWR | os.O_CREAT); os.write(fd, b"x" * 100000)
    t = time.time(); print("   분리:", unmount(), f"{time.time()-t:.1f}초")
    def tr(name, fn):
        t = time.time()
        try: r = repr(fn())[:80]
        except OSError as e: r = f"{type(e).__name__} {errno.errorcode.get(e.errno)} {e.strerror} file={e.filename!r}"
        print(f"   {name}: {r} ({time.time()-t:.1f}초)")
    tr("열린 파일에 쓰기", lambda: os.write(fd, b"y" * 100000)); tr("열린 파일 fsync", lambda: os.fsync(fd)); tr("열린 파일 FULLFSYNC", lambda: fcntl.fcntl(fd, 51)); tr("열린 파일 읽기", lambda: os.pread(fd, 10, 0)); tr("닫기", lambda: os.close(fd))
    tr("stat", lambda: os.stat(p)); tr("다시 열기", lambda: open(p, "r+b")); tr("새 파일", lambda: open(os.path.join(d, "n"), "wb")); tr("makedirs", lambda: os.makedirs(os.path.join(d, "x/y"), exist_ok=True)); tr("disk_usage", lambda: shutil.disk_usage(d))
    print("   폴더가 남아 있나:", os.path.exists(d), "마운트:", os.path.ismount(d))
fs(work, "내장 APFS")
print(sh("ls", "-ld", "/Volumes")[1], os.listdir("/Volumes"), "HD 링크:", [(x, os.path.islink("/Volumes/" + x), os.path.ismount("/Volumes/" + x)) for x in os.listdir("/Volumes")])
rc, o = sh("diskutil", "info", "-plist", "/"); pl = plistlib.loads(o.encode()); print("SolidState", pl.get("SolidState"), pl.get("FilesystemType"))
for kind in ("ExFAT", "HFS+", "APFS", "MS-DOS FAT32"):
    img = os.path.join(work, kind.replace(" ", "").replace("+", "") + ".sparseimage"); vol = "DP" + kind[:2].upper()
    print(sh("hdiutil", "create", "-size", "6g", "-type", "SPARSE", "-fs", kind, "-volname", vol, img)[1][-100:]); print(sh("hdiutil", "attach", img)[1][-120:])
    d = "/Volumes/" + vol
    if not os.path.isdir(d): print("   못 붙임", kind); continue
    try:
        fs(d, kind)
        rc, o = sh("diskutil", "info", "-plist", d); print("   SolidState", plistlib.loads(o.encode()).get("SolidState"))
        gone(d, lambda: sh("hdiutil", "detach", "-force", d)[1][-100:])
    except Exception as e: print("   실패", repr(e))
print("== SMB")
share = "/Users/Shared/dpshare"; os.makedirs(share, exist_ok=True); os.chmod(share, 0o777)
for c in (("sudo", "sysadminctl", "-addUser", "dpnas", "-fullName", "dpnas", "-password", "Dp-nas-12345", "-admin"), ("sudo", "launchctl", "enable", "system/com.apple.smbd"), ("sudo", "launchctl", "bootstrap", "system", "/System/Library/LaunchDaemons/com.apple.smbd.plist"), ("sudo", "sharing", "-a", share, "-S", "dpshare", "-s", "001", "-g", "001"), ("sudo", "pwpolicy", "-u", "dpnas", "-sethashtypes", "SMB-NT", "on"), ("sudo", "dscl", ".", "-passwd", "/Users/dpnas", "Dp-nas-12345")):
    print("  ", c[1:4], sh(*c)[0], sh("true")[1])
os.makedirs(work + "/smb", exist_ok=True)
for u in ("//dpnas:Dp-nas-12345@localhost/dpshare", "//dpnas:Dp-nas-12345@127.0.0.1/dpshare", "//guest:@localhost/dpshare"):
    r = subprocess.run(["mount_smbfs", u, work + "/smb"], capture_output=True, text=True, timeout=60); print("  ", u.split("@")[1], r.returncode, r.stderr.strip())
    if r.returncode == 0: break
if os.path.ismount(work + "/smb"):
    d = work + "/smb"
    try:
        fs(os.path.realpath(d), "SMB", 1 << 30)
        gone(d, lambda: sh("sudo", "umount", "-f", d)[1])
        # 서버가 꺼졌을 때
        r = subprocess.run(["mount_smbfs", u, d], capture_output=True, text=True); print("  다시 붙이기", r.returncode, r.stderr)
        gone(d, lambda: sh("sudo", "launchctl", "bootout", "system/com.apple.smbd")[1])
    except Exception as e: print("   실패", repr(e))
print("== 화면"); print(sh("screencapture", "-x", "/tmp/screen.png"), os.path.exists("/tmp/screen.png") and os.path.getsize("/tmp/screen.png"))
