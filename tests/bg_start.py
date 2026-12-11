import sys, time
sys.path.insert(0, "/Users/samuelmittman/humantype-app")
from AppKit import *; from Foundation import *
import objc, faulthandler; faulthandler.dump_traceback_later(60, exit=True)
import humantype as ht, humantype_ui as ui
from Foundation import NSUserDefaults as _D
_D.standardUserDefaults().setInteger_forKey_(ui.TERMS_VERSION, "ht_terms")  # tests start with the Terms accepted
objc.options.verbose = True
res = []
def check(n, ok, info=""): res.append(ok); print(("PASS " if ok else "FAIL ") + n, info, flush=True)
typed = []
class KB:
    def __init__(s, *a): pass
    def type(s, ch): typed.append(ch)
    def press(s, k): pass
    def release(s, k): pass
ht._CTypesKeyboard = KB
class T(NSObject):
    def go_(self, _):
        c = self.c = ui.AppController.alloc().init()
        NSApplication.sharedApplication().setDelegate_(c); c.applicationDidFinishLaunching_(None)
        _cb = c._tap_callback; c._teardown_global_tap(); c._tap_callback = _cb
        c._tap = "isolated"; c._install_global_tap = lambda: None; c._is_trusted = lambda: True
        c._countdown_secs = 0
        c.showWindow_(None)
        check("window open before", c.window.isVisible())
        c.text_view.setString_("hi there")
        c.start_(None)                        # what the ⌘S shortcut calls
        self.performSelector_withObject_afterDelay_(b"a:", None, 0.5)
    def a_(self, _):
        c = self.c
        check("⌘S: window hidden while it runs", not c.window.isVisible())
        check("⌘S: run is going", c._typing_gen is not None)
        c._target_app = None
        c.state.stop(); c._finish(True)       # run completes
        self.performSelector_withObject_afterDelay_(b"b:", None, 0.5)
    def b_(self, _):
        c = self.c
        check("finished: window stays hidden", not c.window.isVisible())
        c.showWindow_(None)
        check("menu bar Show HumanType brings it back", c.window.isVisible())
        # The Start button still keeps the window up, as before.
        c.text_view.setString_("again")
        c.start_(c)
        check("Start button: window stays on screen", c.window.isVisible())
        c.state.stop(); c._finish(False)
        print(f"{sum(res)}/{len(res)} passed", flush=True); import os; os._exit(0)
app = NSApplication.sharedApplication(); app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
t = T.alloc().init(); t.performSelector_withObject_afterDelay_(b"go:", None, 0.3); app.run()
