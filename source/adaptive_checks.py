"""Independent generated fixtures for adaptive replay, privacy and diagnostic export."""
from pathlib import Path
import tempfile,threading,shutil
from unittest.mock import patch
import smart,adaptive,repair as r,avc,salvage,engine as e
from checks import generate,digest
from smart_checks import pixels
from suite_checks import wait
from simple import Launcher
from PySide6.QtWidgets import QApplication,QFileDialog,QPushButton
from PySide6.QtCore import Qt,QTimer

def run(root):
    state=root/'state'
    state.mkdir()
    original=generate(root/'original.mp4',size='640x352',a=None,duration=3,
        extra=['-x264-params','bframes=0:ref=1:weightp=0:8x8dct=0:cabac=0:psy=0','-crf','26','-g','20'])
    data=original.read_bytes()
    m=data.index(b'mdat')
    payload=data[m+4:data.rindex(b'moov')-4]
    skip=4+avc.integer(payload,0)
    payload=payload[skip:]
    damaged=root/'private-name.mov'
    damaged.write_bytes(data[:m-4]+salvage.be(len(payload)+8)+b'mdat'+payload)
    before=digest(damaged)
    expected=pixels(original)
    stop=smart.Control()
    for i in range(2):
        test=root/f'try{i}.bin'
        shutil.copyfile(damaged,test)
        result=r.process(test,r.SMART,root,smart.Pool([test],root=state,near=False),stop)
        print(i,result.status,flush=True)
        assert result.path and pixels(result.path)==expected,result.report[:2200]
        if i:assert 'local-avc-grid' in result.report
        assert 'ffmpeg.exe' in result.report and 'Код завершения' in result.report
        assert (state/'Reports'/result.trace).exists()
        assert 'private-name' not in (state/'solutions.json').read_text(encoding='utf8')
    app=QApplication.instance() or QApplication([])
    w=Launcher(storage=state)
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    try:
        w.near.setChecked(False)
        w.enqueue([damaged])
        w.start.click()
        wait(app,lambda:w.batch is not None)
        wait(app,lambda:not w.batch)
        assert w.success==1
        export=root/'diagnosis.txt'
        def save():
            dlg=app.activeModalWidget()
            for item in dlg.findChildren(QPushButton):
                if item.text()=='Экспорт отчёта диагностики':item.click();break
            dlg.accept()
        with patch.object(QFileDialog,'getSaveFileName',return_value=(str(export),'txt')):
            QTimer.singleShot(100,save)
            w.show_report(w.active[0])
        txt=export.read_text(encoding='utf-8-sig')
        assert 'ffmpeg.exe' in txt and 'private-name' not in txt and str(root) not in txt
        assert digest(damaged)==before
        print('PASS adaptive replay, local log, GUI export')
    finally:
        w.close()

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as work:run(Path(work))
