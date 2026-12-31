"""Starts TripSorter without a console and shows it in its own window.

Only the standard library is imported at the top: if the installation is incomplete, this file must still be able
to say so. The desktop icon runs it with pythonw. "2 - Start TripSorter.bat" uses server.py, which shares serve()."""
import http.client, io, logging, os, socket, subprocess, sys, threading, time, traceback, webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("TRIPSORTER_PORT", 8765))
URL = f"http://127.0.0.1:{PORT}"
_server = _sock = None


class Problem(Exception):
    """A reason the user can read as it is."""


# ---------- log ----------
class Log(io.TextIOBase):
    """Without a console, everything printed goes here. One older copy is kept."""
    def __init__(self, path, limit=2_000_000):
        self.path, self.limit, self._l = Path(path), limit, threading.RLock()
        self.f = open(self.path, "ab")

    encoding = "utf-8"

    def writable(self):
        return True

    def write(self, s):
        with self._l:
            try:
                if self.f.tell() > self.limit:
                    self.f.close()
                    try:
                        os.replace(self.path, self.path.with_suffix(".old.log"))
                    except OSError:       # open in another program: start over instead of growing
                        open(self.path, "wb").close()
                    self.f = open(self.path, "ab")
                self.f.write(s.encode("utf8", "backslashreplace"))
                self.f.flush()
            except (OSError, ValueError):     # a full disk must not stop the work
                if self.f.closed:
                    try:
                        self.f = open(self.path, "ab")
                    except OSError:
                        pass
        return len(s)


def _quiet(r):
    """Browsers drop video connections all the time. On Windows asyncio reports each one with a traceback."""
    e = r.exc_info[1] if r.exc_info else None
    return not (isinstance(e, ConnectionResetError) and "_call_connection_lost" in r.getMessage())


def _detach():
    """pythonw has no output, and what Windows hands to it instead can break the programs it starts."""
    os.environ["PYTHONUTF8"] = "1"
    if sys.platform != "win32":
        return
    import ctypes, msvcrt
    k = ctypes.windll.kernel32
    k.SetStdHandle.argtypes = [ctypes.c_ulong, ctypes.c_void_p]
    h = msvcrt.get_osfhandle(os.open(os.devnull, os.O_RDWR))
    for n in (-10, -11, -12):
        k.SetStdHandle(n & 0xFFFFFFFF, h)
    exe = Path(sys.executable).with_name("python.exe")     # for helper processes, such as the folder window
    if exe.exists():
        sys.executable = str(exe)


# ---------- port ----------
def claim():
    """The listening socket, or None if the port is in use. Taken before the slow start, so two clicks give one server."""
    s = socket.socket()
    if os.name == "posix":
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", PORT))
        s.listen(128)
        return s
    except OSError:
        s.close()


def probe(timeout=20):
    """Who answers on the port: True for TripSorter, False for something else, None for nobody."""
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        c.connect()
    except OSError:
        return None
    try:
        c.request("GET", "/")
        return b"<title>TripSorter" in c.getresponse().read(4000)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        c.close()


def claim_or_find():
    """The socket, or None when TripSorter is already running."""
    for _ in range(6):
        if s := claim():
            return s
        who = probe()
        if who:
            return None
        if who is False:
            raise Problem(f"Another program is using port {PORT}, which TripSorter needs. Close that program and start TripSorter again. "
                          "If you just closed TripSorter, wait a minute first. If nothing helps, restart the PC.")
        time.sleep(0.5)
    raise Problem(f"Windows did not let TripSorter use port {PORT}. Restart the PC and try again.")


# ---------- window ----------
def browsers():
    """Edge and Chrome can show a page as a window of its own. The user's default comes first."""
    if sys.platform != "win32":
        return []
    import winreg

    def read(hive, key, name=None):
        try:
            with winreg.OpenKey(hive, key) as k:
                return str(winreg.QueryValueEx(k, name)[0])
        except OSError:
            return ""
    order = [("msedge.exe", r"Microsoft\Edge\Application"), ("chrome.exe", r"Google\Chrome\Application")]
    if "chrome" in read(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice", "ProgId").lower():
        order.reverse()
    out = []
    for exe, folder in order:
        found = [read(h, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}").strip('"')
                 for h in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)]
        found += [os.path.join(os.environ[v], folder, exe) for v in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData") if os.environ.get(v)]
        out += [p for p in dict.fromkeys(found) if p and os.path.isfile(p)]
    return out


def open_ui():
    for exe in browsers():
        try:
            subprocess.Popen([exe, f"--app={URL}"], cwd=os.path.dirname(exe))
            return
        except OSError as e:
            print("Could not open", exe, e)
    webbrowser.open(URL)


WAIT = """<!doctype html><html lang="en"><meta charset="utf-8"><title>TripSorter</title>
<style>body{margin:0;height:100vh;display:grid;place-content:center;text-align:center;background:#141517;color:#eceae4;
font:14px/1.45 "Segoe UI Variable Text","Segoe UI",system-ui,sans-serif}p{color:#a3a29b;margin:6px}b{font-size:20px;font-weight:600}</style>
<b id="t">Starting TripSorter</b><p id="p">This takes a few seconds.</p>
<script>let bad=0;const look=async()=>{try{const r=await fetch('/api/summary');if(r.status===200)return location.reload();bad=0}catch{if(++bad>4){
t.textContent='TripSorter could not start';p.textContent='Close this window and start it again from its shortcut.'}}setTimeout(look,500)};look()</script></html>""".encode()


class Splash:
    """Answers on the port while the slow imports run, so the window can open at once."""
    def __init__(self, sock):
        self.sock, self.on = sock, True
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        self.sock.settimeout(0.2)
        while self.on:
            try:
                c, _ = self.sock.accept()
                with c:
                    c.settimeout(0.5)
                    first = c.recv(8192).split(b"\r\n")[0]
                    ok = first.startswith(b"GET / ")
                    body = WAIT if ok else b"{}"
                    c.sendall(b"HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n%s" % (
                        b"200 OK" if ok else b"202 Accepted", b"text/html" if ok else b"application/json", len(body), body))
            except OSError:      # also the timeout
                pass

    def stop(self):
        self.on = False
        self.t.join()


# ---------- run ----------
def serve(app, sock):
    """Runs until stop() is called."""
    import uvicorn
    global _server
    logging.getLogger("asyncio").addFilter(_quiet)
    _server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3))
    _server.run(sockets=[sock])
    if not _server.started:
        raise RuntimeError("The local server did not start")


def stop():
    _server.should_exit = True


def leave():
    """End the process for good, even if a stuck job thread is still there."""
    try:
        import psutil
        for c in psutil.Process().children(recursive=True):
            if c.name().lower().startswith(("ffmpeg", "ffprobe")):     # the browser window can be a child too: leave it
                c.kill()
    except Exception as e:
        print("Could not stop FFmpeg:", e)
    db = sys.modules.get("db")
    if db and db.lock.acquire(timeout=5):
        db.con.close()
    os._exit(0)


def console_start():
    """The way "2 - Start TripSorter.bat" starts it: with a visible window and the default browser."""
    global _sock
    import sqlite3
    try:
        _sock = claim_or_find()
        if not _sock:
            print("TripSorter is already running. Opening it in your browser.")
            webbrowser.open(URL)
            sys.exit()
        import rescue
        if not rescue.run(console_ask):
            sys.exit()
    except (Problem, RuntimeError, OSError, sqlite3.Error) as e:
        sys.exit("\n" + reason(e))


def console_ask(text):
    print("\n" + text + "\n", flush=True)
    try:
        return input("Type Y and press Enter to use the backup. Anything else closes TripSorter: ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def console(app, prepare):
    if "--no-browser" not in sys.argv:
        t = threading.Timer(1.5, lambda: webbrowser.open(URL))
        t.daemon = True
        t.start()
    prepare()
    print(f"\n  TripSorter is running at {URL}\n  Keep this window open. Close it to stop.\n", flush=True)
    serve(app, _sock)
    leave()


def reason(e):
    import sqlite3
    if isinstance(e, Problem):
        return str(e)
    if isinstance(e, ImportError):
        return f'A part of TripSorter is missing. Run "1 - Install" again. ({e})'
    code = getattr(e, "sqlite_errorcode", 0) & 0xFF
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "The library is in use by another program, or by TripSorter while it is still closing. Wait a minute and try again. Nothing is damaged."
    if code == sqlite3.SQLITE_FULL:
        return "The drive is full. Make some space and start TripSorter again."
    if isinstance(e, sqlite3.OperationalError):
        return f"The library could not be opened. Is the drive full, or is the folder protected? ({e})"
    if isinstance(e, sqlite3.DatabaseError):
        return f"The library file is damaged ({e}). Start TripSorter again: it then offers the newest backup."
    return str(e) or type(e).__name__


def message(text):
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "TripSorter", 0x10 | 0x10000 | 0x40000)
    else:
        print(text, file=sys.__stderr__, flush=True)


def ask(text):
    if sys.platform != "win32":
        return console_ask(text)
    import ctypes
    return ctypes.windll.user32.MessageBoxW(None, text, "TripSorter", 0x4 | 0x30 | 0x10000 | 0x40000) == 6


def main():
    log = sock = None
    try:
        os.chdir(ROOT)
        _detach()
        if sys.stdout is None:
            sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf8")
        sock = claim_or_find()
        if not sock:
            return open_ui()
        from config import DATA
        log = DATA / "tripsorter.log"
        sys.stdout = sys.stderr = Log(log)
        print(time.strftime("\n%Y-%m-%d %H:%M:%S  TripSorter starting"))
        splash = Splash(sock)
        import rescue
        if not rescue.run(ask):
            print("The user did not want the backup")
            os._exit(0)
        if "--no-browser" not in sys.argv:
            open_ui()       # before the governor lowers this process, which the browser would inherit
        import server
        server.prepare()
        splash.stop()
        serve(server.app, sock)
        print(time.strftime("%Y-%m-%d %H:%M:%S  TripSorter closed"))
    except BaseException as e:
        traceback.print_exc()
        if sock:
            sock.close()
        message(f"TripSorter could not start.\n\n{reason(e)}" + (f"\n\nDetails are in {log}" if log else ""))
        os._exit(1)
    leave()


if __name__ == "__main__":
    import launcher      # one copy of this module, the one server.py and desktop.py import too
    launcher.main()
