import sys, time, subprocess
sys.path.insert(0, "/Users/samuelmittman/humantype-app")
from AppKit import *; from Foundation import *
import objc, faulthandler; faulthandler.dump_traceback_later(90, exit=True)
import humantype as ht, humantype_ui as ui
from Foundation import NSUserDefaults as _D
_D.standardUserDefaults().setInteger_forKey_(ui.TERMS_VERSION, "ht_terms")  # tests start with the Terms accepted
objc.options.verbose = True
res = []
def check(n, ok, info=""): res.append(ok); print(("PASS " if ok else "FAIL ") + n, info, flush=True)
TEXT = "Hello World! Background typing, 123."
ws = NSWorkspace.sharedWorkspace()
# A fresh TextEdit document, opened without taking focus.
subprocess.run(["osascript", "-e", 'tell application "TextEdit" to make new document'], capture_output=True)
te = [a for a in ws.runningApplications() if a.bundleIdentifier() == "com.apple.TextEdit"][0]
class FakeWS:
    def frontmostApplication(self): return te       # the app ⌘S was pressed in
    def __getattr__(self, n): return getattr(ws, n)
class T(NSObject):
    def go_(self, _):
        c = self.c = ui.AppController.alloc().init()
        NSApplication.sharedApplication().setDelegate_(c); c.applicationDidFinishLaunching_(None)
        _cb = c._tap_callback; c._teardown_global_tap(); c._tap_callback = _cb
        c._tap = "isolated"; c._install_global_tap = lambda: None; c._is_trusted = lambda: True
        c._countdown_secs = 0; c._apply_wpm(300); c._realism_name = "Minimal"
        _D.standardUserDefaults().setFloat_forKey_(0.0, "ht_typo_override")
        c._bg_typing = True
        ui.NSWorkspace = type("W", (), {"sharedWorkspace": staticmethod(lambda: FakeWS())})
        c.text_view.setString_(TEXT)
        c.start_(None)
        self.t0 = time.time(); self.performSelector_withObject_afterDelay_(b"a:", None, 1.0)
    def a_(self, _):
        c = self.c
        if c._typing_gen is not None and time.time() - self.t0 < 40:
            self.performSelector_withObject_afterDelay_(b"a:", None, 1.0); return
        front = ws.frontmostApplication().bundleIdentifier()
        check("TextEdit never came to the front", front != "com.apple.TextEdit", front)
        got = subprocess.run(["osascript", "-e", 'tell application "TextEdit" to get text of front document'],
                             capture_output=True, text=True).stdout.strip()
        check("the full text landed in background TextEdit", got == TEXT, repr(got))
        subprocess.run(["osascript", "-e", 'tell application "TextEdit" to close front document saving no'], capture_output=True)
        print(f"{sum(res)}/{len(res)} passed", flush=True); import os; os._exit(0)
app = NSApplication.sharedApplication(); app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
t = T.alloc().init(); t.performSelector_withObject_afterDelay_(b"go:", None, 0.3); app.run()
