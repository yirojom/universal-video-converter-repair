"""Default one-button workflow and a local, silent preview player."""
import os, threading, time, tempfile
from pathlib import Path
from PySide6.QtCore import QThread,Signal,Qt,QTimer
from PySide6.QtGui import QPixmap,QImage
from PySide6.QtWidgets import QDialog,QSlider,QFileDialog,QCheckBox,QPlainTextEdit
from ui import button,layout,label,ShortLabel,GREEN,MUTED
from main import clock
from suite import Suite,AMBER
import engine as e
import smart,repair as r

class Film(QThread):
    image=Signal(object,float,float)
    def __init__(self,path,at,play):
        super().__init__()
        self.path=path
        self.at=at
        self.play=play
        self.stop=threading.Event()
        self.proc=None
    def run(self):
        try:
            m=e.probe(self.path,self.stop)
            duration=m.duration
            t=min(self.at,max(0,duration-.15))
            with self.path.open('rb') as f,e.spawn([e.FF,'-nostdin','-v','quiet','-threads','2','-ss',str(t),*e.INPUT,
                  '-map','0:V:0','-an','-vf','fps=10,scale=720:404:force_original_aspect_ratio=decrease,pad=720:404:(ow-iw)/2:(oh-ih)/2',
                  '-frames:v','1000000' if self.play else '1','-threads','1','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],f) as proc:
                self.proc=proc
                try:
                    while not self.stop.is_set():
                        data=proc.stdout.read(720*404*3)
                        if len(data)!=720*404*3:break
                        self.image.emit(QImage(data,720,404,QImage.Format_RGB888).copy(),t,duration)
                        if not self.play or self.stop.wait(.097):break
                        t+=.1
                finally:e.kill(proc)
        except (e.Failure,e.Cancelled,OSError,ValueError):pass

    def halt(self):
        self.stop.set()
        if self.proc:
            try:e.kill(self.proc)
            except OSError:pass
        self.wait()

class Preview(QDialog):
    def __init__(self,parent,path):
        super().__init__(parent)
        self.path=path
        self.setWindowTitle('Предпросмотр без звука')
        self.reader=None
        self.time=0
        self.total=0
        self.playing=True
        box=layout(self,True,16)
        self.screen=label('Открываем запись…')
        self.screen.setFixedSize(720,404)
        self.screen.setAlignment(Qt.AlignCenter)
        box.addWidget(self.screen)
        self.slider=QSlider(Qt.Horizontal)
        self.slider.setRange(0,10000)
        box.addWidget(self.slider)
        self.slider.sliderPressed.connect(self.stop)
        self.slider.sliderReleased.connect(self.seek)
        row=layout()
        self.toggle=button('Пауза')
        self.toggle.clicked.connect(self.flip)
        self.stamp=label()
        row.addWidget(self.toggle)
        row.addWidget(self.stamp)
        row.addStretch()
        row.addWidget(label('Предпросмотр без звука','sub'))
        box.addLayout(row)
        self.load()

    def stop(self):
        if self.reader:
            self.reader.halt()
            self.reader.deleteLater()
            self.reader=None

    def seek(self):
        self.time=self.total*self.slider.value()/10000
        self.load()

    def flip(self):
        self.playing=not self.playing
        if self.time>=self.total-.15:self.time=0
        self.load()

    def load(self):
        self.stop()
        self.reader=Film(self.path,self.time,self.playing)
        self.reader.image.connect(self.update_frame)
        self.reader.finished.connect(self.ended)
        self.toggle.setText('Пауза' if self.playing else 'Смотреть')
        self.reader.start()

    def ended(self):
        if self.sender()!=self.reader:return
        if not self.total:self.screen.setText('Не удалось открыть предпросмотр.')
        self.playing=False
        self.toggle.setText('Смотреть')

    def update_frame(self,image,at,duration):
        if self.sender()!=self.reader:return
        self.screen.setPixmap(QPixmap.fromImage(image))
        self.time,self.total=at,duration
        self.stamp.setText(clock(at)+' / '+clock(duration))
        self.slider.setValue(int(at/max(duration,.01)*10000))

    def done(self,code):
        self.stop()
        super().done(code)

class Launcher(Suite):
    def __init__(self,smoke=False,storage=None):
        self.simple=False
        self.only_failed=False
        self.sample_folder=None
        self.restoring=False
        self.storage=None
        self.waiting=False
        if not smoke:
            try:self.storage=storage or smart.state_dir()
            except (OSError,e.Failure,KeyError):pass
        self.previous=smart.load(self.storage,'queue.json',{}) if self.storage else {}
        self.history=smart.load(self.storage,'history.json',[]) if self.storage else []
        super().__init__(smoke)
        self.resize(1120,790)
        self.expert=button('Экспертный режим','nav')
        self.expert.setCheckable(True)
        self.expert.setFixedWidth(185)
        self.expert.clicked.connect(self.change_mode)
        self.layout().itemAt(0).layout().addWidget(self.expert)
        self.actions=layout(gap=8)
        self.layout().insertLayout(2,self.actions)
        def action(text,call):
            b=button(text)
            b.clicked.connect(call)
            self.actions.addWidget(b)
            return b
        self.add_folder=button('Папка','','folder')
        self.add_folder.setToolTip('Добавить видео из папки')
        self.add_folder.clicked.connect(self.pick_input)
        line=self.add.parentWidget().layout().itemAt(0).layout()
        line.addWidget(self.add_folder)
        self.add.setText('Файлы')
        self.choose.setText('Выбрать видео')
        self.retry=action('Повторить неудачные',self.retry_failed)
        self.restore=action('Вернуть очередь',self.restore_queue)
        self.journal=action('Журнал',self.history_dialog)
        self.actions.removeWidget(self.journal)
        self.layout().itemAt(0).layout().insertWidget(5,self.journal)
        self.actions.addStretch()
        self.near=QCheckBox('Искать образцы рядом')
        self.near.setChecked(True)
        self.near.setToolTip('Только в папке исходника. Подпапки не просматриваются.')
        self.actions.addWidget(self.near)
        self.find=action('Папка образцов',self.pick_samples)
        self.open_folder=action('Открыть результаты',self.open_results)
        self.pause=action('Пауза',self.toggle_pause)
        self.mode.setCurrentIndex(r.SMART)
        self.change_mode(smoke)
        if smoke:self.switch(0)
        if not self.storage and not smoke:self.metrics.setText('Сохранение очереди недоступно. Восстановление можно запустить.')

    def change_mode(self,expert):
        self.simple=not expert
        self.expert.setChecked(expert)
        self.expert.setText('Обычный режим' if expert else 'Экспертный режим')
        for b in self.nav:b.setVisible(expert)
        self.panes.setVisible(expert)
        self.switch(3)
        if self.simple:self.start.setText('Восстановить всё')
        else:self.waiting=False
        for row in self.rows.values():
            if row.diagnostic:self.paint_result(row)
            elif self.simple:self.plain(row)
            elif row.media:row.describe()

    def plain(self,row):
        if row.diagnostic:return
        row.desc.setText(str(row.path.parent))
        row.desc.setToolTip(str(row.path.parent))
        if row.media is None:
            row.mark('К проверке',AMBER)
            row.status.setToolTip('Проверим, что сохранилось в записи.')

    def idle(self):
        super().idle()
        if self.simple:
            self.metrics.setText('Видео останутся на этом компьютере. Оригиналы не изменятся.')
            self.message.setText('Добавьте видео или целую папку' if not self.rows else 'Проверяем файлы…' if self.pending else 'В очереди — '+str(len(self.rows)))

    def refresh(self,*args):
        super().refresh(*args)
        if not hasattr(self,'pause'):return
        busy=bool(self.batch)
        self.expert.setEnabled(not busy)
        self.add_folder.setEnabled(not busy and not self.waiting)
        self.journal.setVisible(not busy)
        self.expert.setEnabled(not busy and not self.waiting)

        self.restore.setVisible(not busy and bool(self.previous.get('items')) and not self.rows)
        self.retry.setVisible(not busy and self.page==3 and any(self.failed(row) for row in self.rows.values()))
        self.open_folder.setVisible(not busy and any(row.output for row in self.rows.values()))
        self.pause.setVisible(busy and self.page!=0)
        self.near.setVisible(not self.simple and self.page>=2)
        self.find.setVisible(not self.simple and self.page>=2)
        self.find.setEnabled(not busy)
        self.near.setEnabled(not busy)
        if self.simple and self.rows and not busy:
            self.start.setEnabled(not self.waiting)
            self.start.setText('После проверки…' if self.waiting else 'Восстановить всё')
        if self.waiting and not busy and not self.pending and self.devices is not None:
            self.waiting=False
            QTimer.singleShot(0,self.begin_ready)

    def begin_ready(self):
        self.refresh()
        if self.rows and self.simple and not self.batch:self.begin()

    def scanned(self,key,media,err):
        super().scanned(key,media,err)
        if key in self.rows:
            row=self.rows[key]
            if row.diagnostic:self.paint_result(row)
            elif self.simple:self.plain(row)

    def enqueue(self,files):
        if self.batch:return
        items=[]
        for name in files:
            try:
                p=e.local(name)
                if p.is_dir():items.extend(smart.files(p))
                else:items.append(p)
            except (e.Failure,OSError):continue
        super().enqueue(items)
        for row in self.rows.values():
            if hasattr(row,'preview'):continue
            row.preview=button('Смотреть','report')
            row.preview.clicked.connect(lambda _,x=row:self.preview_file(x))
            row.layout().insertWidget(row.layout().count()-2,row.preview)
            row.preview.hide()
            if self.simple:self.plain(row)
        if items:self.snapshot()
        elif files:self.message.setText('В выбранном месте нет доступных локальных видео.')

    def preview_file(self,row):
        if row.output:
            dlg=Preview(self,row.output)
            dlg.exec()
            dlg.deleteLater()

    def pick_input(self):
        name=QFileDialog.getExistingDirectory(self,'Добавить видео из папки','',QFileDialog.ShowDirsOnly|QFileDialog.DontResolveSymlinks)
        if name:self.enqueue([name])

    def pick_samples(self):
        name=QFileDialog.getExistingDirectory(self,'Папка исправных записей','',QFileDialog.ShowDirsOnly|QFileDialog.DontResolveSymlinks)
        if name:
            try:
                self.sample_folder=e.local(name)
                self.find.setText('Сменить образцы')
                self.find.setToolTip(str(self.sample_folder))
            except (OSError,e.Failure) as exc:self.message.setText(str(exc))

    def open_results(self):
        row=next((x for x in reversed(list(self.rows.values())) if x.output),None)
        if row:self.reveal(row)

    def toggle_pause(self):
        if self.batch:
            control=self.batch.stop
            control.paused=not control.paused
            self.pause.setText('Продолжить' if control.paused else 'Пауза')
            if control.paused:self.metrics.setText('Пауза после текущего шага. Можно продолжить или отменить.')
            else:self.metrics.setText('Продолжаем обработку…')

    def failed(self,row):
        return bool(getattr(row,'diagnostic',None) and row.diagnostic.status in (r.FAIL,r.REF,'Ошибка проверки'))

    def include(self,row):
        if self.only_failed:return self.failed(row)
        if self.simple:return not (row.output and row.diagnostic)
        return True

    def retry_failed(self):
        self.only_failed=True
        try:self.begin()
        finally:self.only_failed=False

    def begin(self):
        if self.batch:return
        if self.simple and self.rows and (self.pending or self.devices is None):
            self.waiting=True
            self.refresh()
            return
        if self.simple and not any(self.include(row) for row in self.rows.values()):
            self.message.setText('Все доступные результаты уже сохранены.')
            return
        self.pause.setText('Пауза')
        super().begin()
        if self.batch:
            for row in self.active:
                row.preview.hide()
                if self.simple:self.plain(row)
            if self.page>=2:self.snapshot()

    def step(self,i,title,fraction):
        if self.simple:
            title=('Проверяем запись' if fraction<.14 else 'Ищем сохранившиеся данные' if fraction<.4 else
                   'Пробуем подходящие способы восстановления' if fraction<.65 else 'Проверяем изображение и звук' if fraction<.95 else 'Сохраняем результат')
        super().step(i,title,fraction)
        if self.batch and self.batch.stop.paused:self.metrics.setText('Пауза после текущего шага.')

    def paint_result(self,row):
        value=row.diagnostic
        row.details.show()
        row.reveal.setVisible(bool(value.path))
        row.preview.setVisible(bool(value.path and value.path.suffix.lower()=='.mp4'))
        if self.simple:
            word=smart.phrase(value)
            short={r.OK:'Готово',r.PART:'Частично',r.FAIL:'Нет видео',r.REF:'Нужен образец',smart.FRAMES:'Снимки'}.get(value.status,value.status)
            if word==smart.SOUND:short='Только звук'
            row.mark(short,GREEN if value.status==r.OK else AMBER,word)
            row.desc.setToolTip(smart.summary(value))
            row.status.setToolTip(word)
        else:
            row.mark({r.PART:'Частично',r.FAIL:'Нет видео',r.REF:'Образец'}.get(value.status,value.status),GREEN if value.path else AMBER,value.report[:1500])

    def outcome(self,i,value):
        super().outcome(i,value)
        row=self.active[i]
        self.paint_result(row)
        self.history.append(time.strftime('%d.%m.%Y %H:%M')+'  ·  '+row.path.name+'  ·  '+smart.phrase(value))
        self.history=self.history[-500:]
        self.persist('history.json',self.history)
        if self.page>=2:self.snapshot()
        self.progress.setValue(int(100*len(self.done)/len(self.active)))
        self.percent.setText(f'{self.progress.value()} %')

    def end_work(self):
        super().end_work()
        if self.simple:
            if len(self.active)==1 and self.done:self.message.setText(smart.phrase(self.active[0].diagnostic))
            self.metrics.setText('Откройте отчёт рядом с файлом, чтобы узнать подробности.')
        if self.page>=2:self.snapshot()

    def history_dialog(self):
        dlg=QDialog(self)
        dlg.setWindowTitle('Журнал на этом компьютере')
        dlg.resize(760,440)
        b=layout(dlg,True,18)
        view=QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText('\n'.join(reversed(self.history)) or 'Очередь ещё не запускалась.')
        b.addWidget(view)
        clear=button('Очистить журнал')
        def clear_log():
            self.history.clear()
            self.persist('history.json',[])
            view.clear()
        clear.clicked.connect(clear_log)
        b.addWidget(clear)
        dlg.exec()
        dlg.deleteLater()

    def persist(self,name,data):
        if not self.storage:return
        try:smart.store(self.storage,name,data)
        except (e.Failure,OSError):self.metrics.setText('Не удалось сохранить состояние очереди на диске.')

    def snapshot(self):
        if not self.storage or self.restoring:return
        records=[]
        for row in self.rows.values():
            result=getattr(row,'diagnostic',None)
            records.append([str(row.path),result.status if result else '',str(row.output or ''),smart.summary(result) if result else '',getattr(result,'trace','')])
        self.previous=dict(items=records,folder=str(self.folder or ''))
        self.persist('queue.json',self.previous)

    def remove(self,key,update=True):
        super().remove(key,update)
        if update:self.snapshot()

    def reset(self):
        self.waiting=False
        super().reset()
        self.snapshot()
        self.refresh()

    def destination(self,p):
        super().destination(p)
        if self.rows:self.snapshot()

    def restore_queue(self):
        self.restoring=True
        try:
            if self.previous.get('folder'):self.destination(e.local(self.previous['folder']))
            records={Path(item[0]):item for item in self.previous['items'] if isinstance(item,list) and len(item) in (4,5)}
            self.enqueue(records)
            for row in self.rows.values():
                _,status,path,description,*links=records[row.path]
                trace=links[0] if links else ''
                if trace and isinstance(trace,str) and Path(trace).name==trace and trace.endswith('.txt') and self.storage:
                    try:
                        report=e.local(self.storage/'Reports'/trace)
                        if report.stat().st_size<=6000000:description=report.read_text(encoding='utf-8-sig')
                    except (OSError,e.Failure,UnicodeError):pass
                if not status:continue
                try:output=e.local(path) if path else None
                except (OSError,e.Failure):continue
                if output and output.suffix.lower() not in ('.mp4','.m4a','.png'):continue
                row.output=output
                row.diagnostic=r.Result(status,description,output)
                row.diagnostic.trace=trace
                self.paint_result(row)
        except (OSError,e.Failure,ValueError,TypeError,KeyError):self.message.setText('Часть очереди уже недоступна.')
        finally:self.restoring=False
        self.refresh()
