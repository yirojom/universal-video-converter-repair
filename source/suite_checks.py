"""Qt workflow checks. Windows platform with a hidden test window."""
from pathlib import Path
import tempfile
import time
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from suite import Suite
from ui import STYLE
from checks import generate
import repair as r

def wait(app,condition,limit=120):
    begin=time.monotonic()
    while not condition():
        app.processEvents()
        if time.monotonic()-begin>limit:
            raise TimeoutError('Не завершено за отведённое время')
        time.sleep(.015)
    app.processEvents()

def check_ui(folder,preview=None):
    app=QApplication([])
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    w=Suite()
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    def snap(name):
        app.processEvents()
        if preview:
            w.grab().save(str(preview/name))
    try:
        p=generate(folder/'Праздник 2026.mp4')
        b=folder/'Камера 02.mp4'
        raw=p.read_bytes()
        b.write_bytes(raw[:raw.rindex(b'moov')-4])
        w.nav[1].click()
        w.enqueue([p,b])
        wait(app,lambda:w.devices is not None and not w.pending)
        w.start.click()
        wait(app,lambda:not w.batch)
        assert w.success==2 and all(row.diagnostic for row in w.active)
        snap('diagnosis.png')
        w.nav[2].click()
        assert w.mode.currentIndex()==r.AUTO and w.reference is None
        w.pick_one.setCurrentIndex(1)
        w.start.click()
        wait(app,lambda:not w.batch)
        assert w.active[0].diagnostic.status==r.REF
        w.set_ref(p)
        w.nav[3].click()
        w.mode.setCurrentIndex(2)
        w.start.click()
        wait(app,lambda:not w.batch)
        print('Queue',w.success,[x.diagnostic.status for x in w.active])
        assert w.success==2
        snap('recovered.png')
        w.nav[0].click()
        w.start.click()
        wait(app,lambda:not w.batch)
        assert w.success==1
        w.reset()
        w.nav[3].click()
        w.enqueue([p,b])
        wait(app,lambda:not w.pending)
        w.start.click()
        wait(app,lambda:w.metrics.raw.startswith('Декодирование') or not w.batch)
        assert w.batch
        w.cancel.click()
        wait(app,lambda:not w.batch)
        assert not w.done and not list(folder.glob('.uvcr-work-*'))
        w.reset()
        w.nav[2].click()
        w.set_ref(None)
        w.mode.setCurrentIndex(r.AUTO)
        available=generate(folder/'Исходник.mp4',extra=['-x264-params','repeat-headers=1'])
        damaged=folder/'Уцелевшие кадры.mp4'
        raw=available.read_bytes()
        damaged.write_bytes(raw[:raw.rindex(b'moov')-4])
        w.enqueue([damaged])
        wait(app,lambda:not w.pending)
        w.start.click()
        wait(app,lambda:not w.batch)
        assert w.success==1 and w.active[0].diagnostic.status==r.PART
        snap('automatic.png')
        print('Qt PASS')
    finally:
        w.abort()
        wait(app,lambda:not w.batch)
        w.close()

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='uvcr-ui-') as name:
        check_ui(Path(name))
