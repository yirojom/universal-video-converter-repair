import os
import queue
import sys
import tempfile
import threading
from pathlib import Path
from PySide6.QtCore import Qt, QThread, Signal, QTranslator, QLibraryInfo, QLocale
from PySide6.QtGui import QIcon, QPalette, QColor
from PySide6.QtWidgets import (QApplication,QFileDialog,QProgressBar,QScrollArea,QStackedWidget,
                               QWidget,QMessageBox)
import engine as e
from ui import (button,card,label,layout,symbol,Combo,Row,ShortLabel,STYLE,GREEN,MUTED)

RED='#ffa1a6'
TYPES=('Видео (*.mkv *.avi *.mov *.webm *.flv *.wmv *.mpeg *.mpg *.m4v *.ts *.mts *.m2ts *.3gp '
       '*.mp4 *.mxf *.vob *.ogv *.divx *.asf *.rm *.rmvb *.f4v *.3g2 *.h264 *.h265 *.hevc *.dv *.y4m);;Все файлы (*)')


class Scanner(QThread):
    found=Signal(object,object,str)
    devices=Signal(object)

    def __init__(self):
        super().__init__()
        self.stop=threading.Event()
        self.pending=queue.Queue()

    def run(self):
        try:
            self.devices.emit(e.hardware(self.stop))
        except Exception:
            self.devices.emit({'h264':[],'hevc':[]})
        while not self.stop.is_set():
            item=self.pending.get()
            if item is None:
                break
            key,path=item
            try:
                self.found.emit(key,e.probe(path,self.stop),'')
            except Exception as exc:
                self.found.emit(key,None,str(exc))


class Batch(QThread):
    status=Signal(int,str)
    progress=Signal(int,object,float,object)
    result=Signal(int,object,str)

    def __init__(self,jobs,opts,folder,devices,mixed=False):
        super().__init__()
        self.jobs=jobs
        self.opts=opts
        self.folder=folder
        self.devices=devices
        self.mixed=mixed
        self.stop=threading.Event()

    def run(self):
        for i,m in enumerate(self.jobs):
            if self.stop.is_set():
                break
            try:
                opts=e.Options(quality=0) if self.mixed and m.compatible else self.opts
                path,mode=e.convert(m,opts,self.folder,self.devices,self.stop,
                                    lambda s:self.status.emit(i,s),
                                    lambda p,v,t:self.progress.emit(i,p,v,t))
                self.result.emit(i,path,mode)
            except e.Cancelled:
                break
            except Exception as exc:
                self.result.emit(i,None,str(exc))


def clock(t):
    if t is None:
        return '—'
    s=int(t+.5)
    return (f'{s//3600} ч ' if s>=3600 else '')+f'{s//60%60:02d}:{s%60:02d}'


class Window(QWidget):
    def __init__(self,smoke=False):
        super().__init__()
        self.smoke=smoke
        self.rows={}
        self.pending=set()
        self.devices=None
        self.batch=None
        self.folder=None
        self.closing=False
        self.setObjectName('main')
        self.setWindowTitle('Universal Video Converter & Repair')
        self.setWindowIcon(QIcon(symbol('logo',128)))
        self.resize(1120,760)
        self.setMinimumSize(900,620)
        self.setAcceptDrops(True)
        root=layout(self,True,20,12)
        bar=layout(gap=12)
        logo=label()
        logo.setPixmap(symbol('logo',40))
        bar.addWidget(logo)
        bar.addWidget(label(self.windowTitle(),'title'))
        bar.addStretch()
        shield=label()
        shield.setPixmap(symbol('shield',18))
        bar.addWidget(shield)
        bar.addWidget(label('Обработка на этом компьютере','local'))
        root.addLayout(bar)
        body=layout(gap=16)
        body.addWidget(self.queue_panel(),1)
        body.addWidget(self.settings_panel())
        root.addLayout(body,1)
        root.addWidget(self.bottom())
        self.refresh()
        self.scanner=Scanner()
        self.scanner.found.connect(self.scanned)
        self.scanner.devices.connect(self.detected)
        self.scanner.start()

    def queue_panel(self):
        panel=card()
        b=layout(panel,True,19,14)
        line=layout()
        line.addWidget(label('Очередь','head'))
        self.count=label('0','count')
        line.addWidget(self.count)
        line.addStretch()
        self.clear=button('Очистить','text')
        self.clear.clicked.connect(self.reset)
        line.addWidget(self.clear)
        self.add=button('Добавить','','plus')
        self.add.clicked.connect(self.pick)
        line.addWidget(self.add)
        b.addLayout(line)
        self.stack=QStackedWidget()
        self.empty=card('drop')
        center=layout(self.empty,True,8,10)
        center.addStretch()
        art=label()
        art.setPixmap(symbol('stack',78))
        for w in (art,label('Перетащите видео сюда','head'),label('MKV, AVI, MOV, WEBM, TS и другие форматы','sub')):
            center.addWidget(w,0,Qt.AlignCenter)
        center.addSpacing(6)
        self.choose=button('Выбрать файлы','primary','plus','#09241e')
        self.choose.clicked.connect(self.pick)
        center.addWidget(self.choose,0,Qt.AlignCenter)
        center.addStretch()
        self.stack.addWidget(self.empty)
        scroll=QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rows=QWidget()
        rows.setObjectName('rows')
        self.listbox=layout(rows,True,gap=7)
        self.listbox.addStretch()
        scroll.setWidget(rows)
        self.scroll=scroll
        self.stack.addWidget(scroll)
        b.addWidget(self.stack,1)
        self.tip=button('Перенести потоки без потери качества','tip')
        self.tip.clicked.connect(self.use_copy)
        b.addWidget(self.tip)
        b.addWidget(label('Папка сохранения','sub'))
        line=layout()
        folder=label()
        folder.setPixmap(symbol('folder',21))
        line.addWidget(folder)
        self.where=ShortLabel('Рядом с исходными файлами')
        line.addWidget(self.where,1)
        self.default_folder=button('','del','close',MUTED)
        self.default_folder.setToolTip('Сохранять рядом с исходными файлами')
        self.default_folder.clicked.connect(lambda:self.destination(None))
        self.default_folder.hide()
        line.addWidget(self.default_folder)
        self.browse=button('Изменить')
        self.browse.clicked.connect(self.pick_folder)
        line.addWidget(self.browse)
        b.addLayout(line)
        return panel

    def use_copy(self):
        if self.tip.isCheckable():
            self.refresh()
        else:
            self.quality.setCurrentIndex(0)

    def settings_panel(self):
        panel=card()
        panel.setFixedWidth(342)
        b=layout(panel,True,20,7)
        head=layout()
        head.addWidget(label('Параметры','head'))
        head.addStretch()
        head.addWidget(label('MP4','count'))
        b.addLayout(head)
        self.codec=Combo(['H.264 / AVC','H.265 / HEVC'])
        self.quality=Combo(e.QUALITY)
        self.quality.setCurrentIndex(2)
        self.res=Combo(e.RES)
        self.fps=Combo(e.FPS)
        self.gpu=Combo(['Автоматически',*e.ENGINES.values()])
        for name,c in [('Видеокодек',self.codec),('Качество',self.quality),('Разрешение',self.res),
                       ('Частота кадров, кадр/с',self.fps),('Кодировщик',self.gpu)]:
            b.addStretch()
            b.addWidget(label(name,'sub'))
            b.addWidget(c)
            c.currentIndexChanged.connect(self.refresh)
        self.device_info=ShortLabel('Проверка оборудования…','sub')
        b.addWidget(self.device_info)
        return panel

    def bottom(self):
        panel=card()
        b=layout(panel,pad=19,gap=24)
        col=layout(vertical=True,gap=7)
        head=layout()
        self.message=ShortLabel('Добавьте видео для конвертации','value')
        head.addWidget(self.message,1)
        self.percent=label('0 %','percent')
        head.addWidget(self.percent)
        col.addLayout(head)
        self.progress=QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setValue(0)
        col.addWidget(self.progress)
        self.metrics=ShortLabel('Скорость  —       Осталось  —','sub')
        col.addWidget(self.metrics)
        b.addLayout(col,1)
        self.start=button('Конвертировать','start','play','#09241e')
        self.start.setFixedWidth(244)
        self.start.clicked.connect(self.begin)
        self.cancel=button('Отменить','cancel')
        self.cancel.setFixedWidth(244)
        self.cancel.clicked.connect(self.abort)
        self.cancel.hide()
        b.addWidget(self.start)
        b.addWidget(self.cancel)
        return panel

    def pick(self):
        files,_=QFileDialog.getOpenFileNames(self,'Выберите видео','',TYPES,options=QFileDialog.DontResolveSymlinks)
        self.enqueue(files)

    def pick_folder(self):
        d=QFileDialog.getExistingDirectory(self,'Выберите папку сохранения',str(self.folder or ''),
                                           QFileDialog.ShowDirsOnly|QFileDialog.DontResolveSymlinks)
        if d:
            try:
                self.destination(e.local(d))
            except Exception as exc:
                self.message.setText(str(exc))

    def destination(self,p):
        self.folder=p
        self.where.setText(str(p) if p else 'Рядом с исходными файлами')
        self.default_folder.setVisible(bool(p))

    def highlight(self,active):
        self.empty.setProperty('drag',active)
        self.empty.style().unpolish(self.empty)
        self.empty.style().polish(self.empty)

    def dragEnterEvent(self,ev):
        if not self.batch and ev.mimeData().hasUrls() and any(u.isLocalFile() for u in ev.mimeData().urls()):
            ev.acceptProposedAction()
            self.highlight(True)

    def dragLeaveEvent(self,ev):
        self.highlight(False)

    def dropEvent(self,ev):
        self.highlight(False)
        if not self.batch:
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            self.enqueue([u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()])

    def enqueue(self,files):
        if self.batch or not files:
            return
        existing={r.path for r in self.rows.values()}
        for name in files:
            path=Path(name)
            if path in existing:
                continue
            existing.add(path)
            key=object()
            row=Row(path)
            self.rows[key]=row
            self.listbox.insertWidget(self.listbox.count()-1,row)
            row.remove.clicked.connect(lambda checked=False,k=key:self.remove(k))
            row.reveal.clicked.connect(lambda checked=False,r=row:self.reveal(r))
            self.pending.add(key)
            self.scanner.pending.put((key,path))
        self.idle()

    def reveal(self,row):
        if row.output:
            try:
                os.startfile(str(e.local(row.output.parent)))
            except Exception as exc:
                self.message.setText('Папка недоступна. '+str(exc))

    def remove(self,key,update=True):
        if self.batch:
            return
        row=self.rows.pop(key)
        self.pending.discard(key)
        self.listbox.removeWidget(row)
        row.deleteLater()
        if update:
            self.idle()

    def reset(self):
        for k in list(self.rows):
            self.remove(k,False)
        self.idle()

    def scanned(self,key,media,err):
        if key not in self.rows:
            return
        self.pending.discard(key)
        row=self.rows[key]
        row.media=media
        if media:
            row.describe()
            row.mark('В очереди')
        else:
            row.mark('Ошибка',RED,err)
        self.idle()
        if self.smoke and not self.pending and '--smart-test' not in sys.argv:
            if all(r.media for r in self.rows.values()):
                self.begin()
            else:
                QApplication.exit(3)

    def detected(self,devices):
        self.devices=devices
        self.refresh()

    def idle(self):
        self.progress.setValue(0)
        self.percent.setText('0 %')
        self.metrics.setText('Скорость  —       Осталось  —')
        valid=sum(bool(r.media) for r in self.rows.values())
        self.message.setText('Анализ файлов…' if self.pending else
                             f'Файлов к обработке — {valid}' if valid else
                             'Нет доступных видеодорожек' if self.rows else 'Добавьте видео для конвертации')
        self.refresh()

    def options(self):
        return e.Options(('h264','hevc')[self.codec.currentIndex()],self.quality.currentIndex(),
                         e.RES[self.res.currentText()],e.FPS[self.fps.currentText()],
                         ['auto',*e.ENGINES][self.gpu.currentIndex()])

    def refresh(self,*args):
        opts=self.options()
        valid=[r.media for r in self.rows.values() if r.media]
        busy=bool(self.batch)
        self.count.setText(str(len(self.rows)))
        self.stack.setCurrentIndex(int(bool(self.rows)))
        self.clear.setEnabled(bool(self.rows) and not busy)
        for w in (self.quality,self.browse,self.default_folder,self.add,self.choose):
            w.setEnabled(not busy)
        for w in (self.res,self.fps,self.codec,self.gpu):
            w.setEnabled(not busy and bool(opts.quality))
        self.start.setEnabled(bool(valid) and not busy and not self.pending and self.devices is not None)
        self.start.setVisible(not busy)
        self.cancel.setVisible(busy)
        can_copy=sum(m.compatible for m in valid)
        suggest=bool(can_copy and opts.quality and not self.pending and not opts.resolution and not opts.fps)
        mixed=suggest and can_copy<len(valid)
        self.tip.setVisible(suggest and not busy)
        if not mixed:
            self.tip.setChecked(False)
        self.tip.setCheckable(mixed)
        if mixed:
            action='Перенос включён' if self.tip.isChecked() else 'Включить перенос без потерь'
            self.tip.setText(f'{action}  ·  {can_copy} из {len(valid)}')
            self.tip.setToolTip('Остальные видео будут перекодированы по выбранным параметрам.')
        else:
            self.tip.setText('Перенести потоки без потери качества')
            self.tip.setToolTip('Сохранить исходные видео и звук без перекодирования.')
        if not opts.quality:
            info='Исходные видео и звук без изменений'
        elif self.devices is None:
            info='Проверка оборудования…'
        else:
            gpu=self.devices[opts.codec]
            if opts.device=='auto':
                info='Выбран  ·  '+e.ENGINES[gpu[0] if gpu else 'cpu']
            elif opts.device!='cpu' and opts.device not in gpu:
                info='Недоступен · используется процессор'
            else:
                info='Доступен  ·  '+e.ENGINES[opts.device]
        self.device_info.setText(info)

    def begin(self):
        if self.batch or not self.start.isEnabled():
            return
        self.active=[r for r in self.rows.values() if r.media]
        self.done=set()
        self.success=0
        self.cancel.setEnabled(True)
        self.cancel.setText('Отменить')
        self.batch=Batch([r.media for r in self.active],self.options(),self.folder,self.devices,self.tip.isChecked())
        for r in self.rows.values():
            r.remove.setEnabled(False)
            if r.media:
                r.output=None
                r.reveal.hide()
                r.describe()
                r.mark('В очереди')
        self.refresh()
        self.batch.status.connect(self.stage)
        self.batch.progress.connect(self.tick)
        self.batch.result.connect(self.result)
        self.batch.finished.connect(self.finished)
        self.tick(0,0,0,None)
        self.batch.start()

    def stage(self,i,name):
        row=self.active[i]
        self.scroll.ensureWidgetVisible(row)
        self.message.setText(f'{i+1} из {len(self.active)}  ·  {row.path.name}  ·  {name}')
        row.mark(name if name=='Проверка MP4' else 'Обработка',GREEN)

    def tick(self,i,pct,speed,eta):
        total=int((i*100+(pct or 0))/len(self.active))
        self.progress.setValue(total)
        self.percent.setText(f'{total} %' if pct is not None else '…')
        if pct is not None:
            self.active[i].mark(f'{int(pct)} %',GREEN)
        rate=f'{speed:.2f}×' if speed else '—'
        self.metrics.setText(f'Скорость  {rate}       Осталось до конца файла  {clock(eta)}')

    def result(self,i,path,detail):
        self.done.add(i)
        row=self.active[i]
        if path:
            self.success+=1
            row.output=path
            row.reveal.show()
            row.mark('Готово',GREEN,f'{path.name}  ·  {detail}\n{path}')
        else:
            row.mark('Ошибка',RED,detail)

    def abort(self):
        if self.batch:
            self.cancel.setEnabled(False)
            self.cancel.setText('Остановка…')
            self.batch.stop.set()

    def finished(self):
        self.batch.wait()
        cancelled=len(self.done)<len(self.active)
        for i,r in enumerate(self.active):
            if i not in self.done:
                r.mark('Отменено')
        for r in self.rows.values():
            r.remove.setEnabled(True)
        self.batch.deleteLater()
        self.batch=None
        self.refresh()
        if not cancelled:
            self.progress.setValue(100)
            self.percent.setText('100 %')
        failed=len(self.done)-self.success+len(self.rows)-len(self.active)
        self.message.setText(('Остановлено' if cancelled else 'Обработка завершена')+
                             f'  ·  Сохранено {self.success}  ·  Ошибок {failed}')
        self.metrics.setText('Наведите на строку результата, чтобы увидеть подробности.')
        if self.smoke:
            QApplication.exit(0 if self.success==len(self.active) else 4)
        elif self.closing:
            self.close()

    def closeEvent(self,event):
        if self.batch:
            self.closing=True
            self.abort()
            event.ignore()
        else:
            self.stop_scanner()
            event.accept()

    def stop_scanner(self):
        self.scanner.stop.set()
        self.scanner.pending.put(None)
        self.scanner.wait()


def main(window_class=Window):
    app=QApplication(sys.argv[:1])
    app.setStyle('Fusion')
    QLocale.setDefault(QLocale('ru_RU'))
    translator=QTranslator()
    translator.load('qtbase_ru',QLibraryInfo.path(QLibraryInfo.TranslationsPath))
    app.installTranslator(translator)
    pal=app.palette()
    for role,c in [(QPalette.Window,'#10141c'),(QPalette.WindowText,'#eef2f8'),(QPalette.Text,'#eef2f8'),
                   (QPalette.Base,'#191f2a'),(QPalette.Button,'#293344'),(QPalette.ButtonText,'#eef2f8'),
                   (QPalette.Highlight,'#266355'),(QPalette.HighlightedText,'#ffffff')]:
        pal.setColor(role,QColor(c))
    app.setPalette(pal)
    app.setStyleSheet(STYLE)
    smoke=any(flag in sys.argv for flag in ('--self-test','--repair-test','--reference-test','--auto-test','--deep-test','--smart-test'))
    if not all(Path(f).is_file() for f in (e.FF,e.PROBE)):
        if not smoke:
            QMessageBox.critical(None,'Неполная сборка','В папке bin нужны ffmpeg.exe и ffprobe.exe. Восстановите папку программы.')
        return 2
    if len(sys.argv)==4 and sys.argv[1]=='--verify-recovery':
        from regression import workflow
        return workflow(app,window_class,Path(sys.argv[2]),Path(sys.argv[3]))
    w=window_class(smoke)
    try:
        if smoke:
            with tempfile.TemporaryDirectory(prefix='uvc-test-') as d:
                experimental='--deep-test' in sys.argv or '--smart-test' in sys.argv
                automatic='--auto-test' in sys.argv or experimental
                sample=Path(d)/('Источник.mp4' if automatic or '--reference-test' in sys.argv else 'Проверка.mkv')
                rc,_,_=e.call([e.FF,'-v','error','-f','lavfi','-i','testsrc2=s=640x360:r=24:d=1',
                                '-f','lavfi','-i','sine=duration=1','-c:v','libx264','-c:a','aac',
                                *(['-x264-params','repeat-headers=1'] if automatic and not experimental else []),str(sample)],
                               threading.Event(),30)
                if rc:
                    return 5
                if automatic or '--reference-test' in sys.argv:
                    import repair
                    damaged=Path(d)/'Без индекса.mp4'
                    raw=sample.read_bytes()
                    damaged.write_bytes(raw[:raw.rindex(b'moov')-4])
                    if '--smart-test' in sys.argv:
                        w.change_mode(False)
                        w.storage=Path(d)
                        w.enqueue([damaged])
                        w.start.click()
                        code=app.exec()
                        if code or not w.active[0].output:return 10
                        verified=repair.analyze(w.active[0].output,threading.Event())
                        return 0 if verified.usable and verified.frames==24 else 11
                    if automatic:
                        result=repair.process(damaged,repair.MAXIMUM if experimental else repair.AUTO,None,None,threading.Event())
                        if not result.path or result.status!=repair.PART:
                            return 8
                        test=repair.analyze(result.path,threading.Event())
                        return 0 if test.usable and test.frames==24 else 9
                    result=repair.process(damaged,2,None,sample,threading.Event())
                    return 0 if result.path and result.path.suffix=='.mp4' and 'Untrunc' in result.report else 7
                if '--repair-test' in sys.argv:
                    w.switch(2)
                w.enqueue([sample])
                return app.exec()
        w.show()
        return app.exec()
    finally:
        w.stop_scanner()


if __name__=='__main__':
    sys.exit(main())
