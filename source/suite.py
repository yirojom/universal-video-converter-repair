"""Universal Video Converter & Repair. Four views, one local media queue."""
import threading
import smart
import time
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QApplication,QCheckBox,QDialog,QFileDialog,QPlainTextEdit,
                               QStackedWidget,QSizePolicy)
from main import Window,main,RED
from ui import button,card,label,layout,Combo,ShortLabel,GREEN,MUTED
import engine as e
import repair as r

AMBER='#ffcd89'
PAGES=['Конвертация видео','Диагностика видео','Восстановление видео','Пакетное восстановление']
ACTION=['Конвертировать','Проверить видео','Восстановить','Восстановить очередь']
EXTRA="""
QPushButton#nav {border:1px solid #293445;background:#191f2a;color:#a6b3c5;
    padding:0 6px;border-radius:10px;font-size:14px;min-height:40px;}
QPushButton#nav:hover {background:#253141;color:white;}
QPushButton#nav:checked {background:#1b3c38;color:#84efd2;border-color:#388576;}
QPushButton#nav:disabled:!checked {color:#738197;}
QPushButton#report {border:0;background:#283849;color:#aee3f7;padding:0 8px;min-height:30px;font-size:13px;}
QPushButton#report:hover {background:#365266;}
QPlainTextEdit {background:#111822;color:#e5edf7;border:1px solid #303c4d;border-radius:10px;
                 padding:9px;selection-background-color:#37635d;font-size:14px;}
QCheckBox {spacing:8px;font-size:13px;color:#c7d4e4;}
QCheckBox::indicator {width:15px;height:15px;}
QDialog {background:#151c26;}
"""
def paragraph(text):
    l=label(text,'sub')
    l.setWordWrap(True)
    l.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
    return l


class Work(QThread):
    change=Signal(int,str,float)
    result=Signal(int,object)
    def __init__(self,paths,mode,folder,reference,gpu,sync,compat,extras):
        super().__init__()
        self.stop=smart.Control()
        self.pool=None
        self.params=mode,folder,reference
        self.paths=paths
        self.gpu=gpu
        self.sync=sync
        self.compat=compat
        self.extras=extras

    def run(self):
        if self.pool:
            try:self.pool.prepare(self.stop)
            except e.Cancelled:return
            except Exception as exc:self.pool.errors.append(str(exc))
        for i,path in enumerate(self.paths):
            if self.stop.is_set():
                break
            last=[0,'',0]
            worker=threading.get_ident()
            def notify(title,fraction):
                if threading.get_ident()==worker:self.stop.boundary()
                now=time.monotonic()
                if last[1]!=title or now-last[0]>.12:
                    last[:]=now,title,max(fraction,last[2])
                    self.change.emit(i,title,min(.99,last[2]))
            try:
                self.stop.boundary()
                args=(*self.params[:2],self.pool) if self.pool else self.params
                result=r.process(path,*args,self.stop,notify,self.gpu,self.sync,self.compat,self.extras)
                if self.params[0]==r.SMART and result.status==r.FAIL and not hasattr(result,'note'):smart.report(path,self.params[1],result)
            except e.Cancelled:
                return
            except Exception as exc:
                result=r.Result('Ошибка проверки' if self.params[0]<0 else r.FAIL,
                                'Операцию не удалось завершить.\n'+str(exc))
            self.result.emit(i,result)


class Suite(Window):
    def __init__(self,smoke=False):
        self.page=0
        self.reference=None
        super().__init__(smoke)
        self.setStyleSheet(EXTRA)
        self.nav=[]
        nav=layout(gap=8)
        for i,name in enumerate(PAGES):
            item=button(name,'nav')
            item.setCheckable(True)
            item.clicked.connect(lambda _,n=i:self.switch(n))
            nav.addWidget(item,1)
            self.nav.append(item)
        self.layout().insertLayout(1,nav)
        self.switch(0)
        if QApplication.primaryScreen().availableGeometry().height()<770:
            self.layout().setContentsMargins(14,10,14,10)
            self.layout().setSpacing(8)
            self.resize(1060,670)

    def settings_panel(self):
        self.panes=QStackedWidget()
        self.panes.setFixedWidth(342)
        self.panes.addWidget(super().settings_panel())
        diag=card()
        b=layout(diag,True,18,12)
        b.addWidget(label('Полная диагностика','head'))
        b.addWidget(paragraph('Все файлы очереди проверяются последовательно. Диагностика не создаёт копий видео.'))
        for title,desc in [
                ('Контейнер','Заголовки, индекс, moov, метаданные и длительность.'),
                ('Изображение и звук','Декодирование записи целиком, чёрные кадры, тишина и ошибки потоков.'),
                ('Временная шкала','Проверка PTS, DTS, сдвига дорожек и перехода к разным позициям.')]:
            b.addStretch()
            b.addWidget(label(title,'value'))
            b.addWidget(paragraph(desc))
        b.addStretch()
        self.gpu_check=QCheckBox('Проба декодера NVIDIA')
        self.gpu_check.setChecked(True)
        b.addWidget(self.gpu_check)
        b.addWidget(paragraph('Основная проверка всегда выполняется программно.'))
        self.panes.addWidget(diag)
        pane=card()
        b=layout(pane,True,16,6)
        b.addWidget(label('Восстановление','head'))
        self.pick_one=Combo([])
        b.addWidget(self.pick_one)
        self.batch_info=paragraph('Обработка всей очереди по одному файлу.')
        b.addWidget(self.batch_info)
        b.addStretch()
        b.addWidget(label('Режим','sub'))
        self.mode=Combo(r.MODES)
        self.mode.setCurrentIndex(r.AUTO)
        b.addWidget(self.mode)
        self.explain=paragraph('')
        self.mode.currentIndexChanged.connect(self.mode_changed)
        b.addWidget(self.explain)
        b.addStretch()
        b.addWidget(label('Эталоны · необязательно','value'))
        b.addWidget(paragraph('До 12 записей MP4 или MOV. Подходящий образец определяется пробой декодирования.'))
        line=layout(gap=5)
        self.ref_button=button('Добавить эталоны','','folder')
        self.ref_button.clicked.connect(self.choose_ref)
        line.addWidget(self.ref_button,1)
        self.reset_ref=button('','del','close',MUTED)
        self.reset_ref.setToolTip('Убрать все эталоны')
        self.reset_ref.clicked.connect(lambda:self.set_ref(None))
        line.addWidget(self.reset_ref)
        b.addLayout(line)
        self.ref_name=ShortLabel('','sub')
        b.addWidget(self.ref_name)
        self.set_ref(None)
        b.addStretch()
        self.sync=QCheckBox('Корректировать сдвиг дорожек')
        self.sync.setChecked(True)
        self.sync.setToolTip('Для дорожек близкой длительности. Отключите, если звук должен начинаться позже.')
        b.addWidget(self.sync)
        self.compat=QCheckBox('Нужна совместимость с H.264')
        self.compat.setToolTip('Включите, если проигрыватель показывает чёрный экран из-за кодека. Другие кодеки будут перекодированы.')
        b.addWidget(self.compat)
        self.export=QCheckBox('Сохранить кадры, H.264 и звук')
        self.export.setToolTip('Экспорт в отдельный каталог. Если видео не декодируется, сырой поток помечается как непроверенный.')
        b.addWidget(self.export)
        b.addWidget(paragraph('Оригиналы не изменяются. Копии получают суффикс _repaired.'))
        self.mode_changed()
        self.panes.addWidget(pane)
        return self.panes

    def mode_changed(self,*args):
        self.compat.setEnabled(self.mode.currentIndex()!=0)
        self.explain.setText([
            'Пересборка контейнера, индекса и меток времени без перекодирования.',
            'Сначала перенос потоков. При необходимости — программное кодирование H.264.',
            'Поиск SPS/PPS, ключевых кадров и групп GOP. Сравнение образцов и проверка фрагментов.',
            'Поиск в самом файле с проверкой результата. При потере SPS/PPS попробуйте максимальный режим.',
            'Перебор гипотез SPS/PPS и поиск AAC. До 2 часов на запись.',
            'Автопоиск образцов, проверка потоков и подбор параметров до 2 часов на файл.'
            ][self.mode.currentIndex()])

    def set_ref(self,path):
        from deep import refs
        paths=refs(path)
        self.reference=paths or None
        self.ref_name.setText(f'Выбрано — {len(paths)}  ·  {paths[0].name}' if paths else 'Поиск в исходной записи')
        self.ref_name.setToolTip('\n'.join(str(p) for p in paths))
        self.reset_ref.setVisible(bool(path))

    def choose_ref(self):
        name,_=QFileDialog.getOpenFileNames(self,'Исправные записи с той же камеры','','Записи (*.mp4 *.mov *.m4v *.3gp);;Все файлы (*)',
                                          options=QFileDialog.DontResolveSymlinks)
        if name:
            try:
                paths=list(dict.fromkeys([*(self.reference or []),*(e.local(n) for n in name)]))
                if len(paths)>12:
                    self.message.setText('Можно выбрать до 12 эталонов за один проход.')
                    return
                self.set_ref(paths)
            except Exception as exc:
                self.message.setText(str(exc))

    def switch(self,n):
        if self.batch:
            return
        self.page=n
        for i,tab in enumerate(self.nav):
            tab.setChecked(i==n)
        self.panes.setCurrentIndex(min(2,n))
        self.start.setText(ACTION[n])
        self.pick_one.setVisible(n==2)
        self.batch_info.setVisible(n==3)
        self.idle()

    def enqueue(self,files):
        super().enqueue(files)
        for row in self.rows.values():
            if not hasattr(row,'details'):
                row.details=button('Отчёт','report')
                row.details.hide()
                row.layout().insertWidget(row.layout().count()-2,row.details)
                row.details.clicked.connect(lambda _,x=row:self.show_report(x))
                row.diagnostic=None
        self.update_choice()

    def update_choice(self):
        prev=self.pick_one.currentData()
        self.pick_one.clear()
        for row in self.rows.values():
            self.pick_one.addItem(row.path.name,row.path)
            self.pick_one.setItemData(self.pick_one.count()-1,str(row.path),Qt.ToolTipRole)
            if row.path==prev:
                self.pick_one.setCurrentIndex(self.pick_one.count()-1)

    def remove(self,key,update=True):
        super().remove(key,update)
        if update:
            self.update_choice()

    def reset(self):
        super().reset()
        self.update_choice()

    def idle(self):
        super().idle()
        if self.page:
            if not self.pending:
                self.message.setText('Файлов в очереди — '+str(len(self.rows)) if self.rows else 'Добавьте видео для проверки')
            self.metrics.setText('Анализируются и файлы, которые не открываются.')
            for row in self.rows.values():
                if not row.media and not getattr(row,'diagnostic',None) and row.status.text()=='Ошибка':
                    row.mark('Нужна проверка',AMBER)

    def refresh(self,*args):
        super().refresh(*args)
        if not hasattr(self,'nav'):
            return
        for tab in self.nav:
            tab.setEnabled(not self.batch)
        self.panes.setEnabled(not self.batch)
        if self.page:
            self.start.setEnabled(bool(self.rows) and not self.pending and not self.batch and self.devices is not None)
            self.tip.hide()
            if self.page==1:
                self.browse.setEnabled(False)
                self.default_folder.setEnabled(False)

    def include(self,row):return True

    def begin(self):
        if self.batch or not self.start.isEnabled():
            return
        if not self.page:
            for row in self.rows.values():
                if row.media:
                    row.details.hide()
                    row.diagnostic=None
            super().begin()
            return
        self.active=[row for row in self.rows.values() if (self.page!=2 or row.path==self.pick_one.currentData()) and self.include(row)]
        if not self.active:
            return
        self.done=set()
        self.success=0
        self.cancel.setEnabled(True)
        self.cancel.setText('Отменить')
        for row in self.rows.values():
            row.remove.setEnabled(False)
        for row in self.active:
            row.details.hide()
            row.diagnostic=None
            row.reveal.hide()
            row.output=None
            row.mark('В очереди')
            row.describe()
        simple=getattr(self,'simple',False)
        mode=-1 if self.page==1 else r.SMART if simple else self.mode.currentIndex()
        gpu=bool(self.gpu_check.isChecked() and any('nvenc' in values for values in self.devices.values()))
        self.batch=Work([x.path for x in self.active],mode,self.folder,self.reference,gpu,True if simple else self.sync.isChecked(),False if simple else self.compat.isChecked(),False if simple else self.export.isChecked())
        self.batch.stop.storage=getattr(self,'storage',None)
        if mode==r.SMART:
            pool=smart.Pool([row.path for row in self.rows.values()],self.reference,getattr(self,"sample_folder",None),getattr(self,"storage",None),not hasattr(self,"near") or self.near.isChecked())
            for row in self.rows.values():
                if row.media:
                    m=row.media
                    pool.media[row.path]=m
                    pool.groups[m.video,m.width,m.height,m.audio].append(row.path)
            self.batch.pool=pool
        self.refresh()
        self.batch.change.connect(self.step)
        self.batch.result.connect(self.outcome)
        self.batch.finished.connect(self.end_work)
        self.step(0,'Подготовка',0)
        self.batch.start()

    def step(self,i,title,fraction):
        row=self.active[i]
        if i not in self.done:
            row.mark(f'{int(100*fraction)} %',GREEN)
        self.scroll.ensureWidgetVisible(row)
        value=int((i+fraction)*100/len(self.active))
        self.progress.setValue(value)
        self.percent.setText(f'{value} %')
        self.message.setText(f'{i+1} из {len(self.active)}  ·  {row.path.name}')
        self.metrics.setText(title)

    def outcome(self,i,result):
        self.done.add(i)
        row=self.active[i]
        row.diagnostic=result
        row.details.show()
        row.output=result.path
        row.reveal.setVisible(bool(result.path))
        if result.path or (self.page==1 and result.status!='Ошибка проверки'):
            self.success+=1
        color=GREEN if result.status in (r.OK,'Проверено') else RED if result.status in (r.FAIL,'Ошибка проверки') else AMBER
        desc=str(result.path.name) if result.path else next((line[2:] for line in result.report.splitlines()
                                                          if line.startswith('• ')),'См. отчёт о проверке')
        short={r.REF:'Можно указать эталон',r.FAIL:'Не восстановлено',r.PART:'Частично'}.get(result.status,result.status)
        row.mark(short,color,desc)
        row.status.setToolTip(result.status)
        row.desc.setToolTip(result.report[:1800])

    def end_work(self):
        self.batch.wait()
        cancelled=len(self.done)<len(self.active)
        for i,row in enumerate(self.active):
            if i not in self.done:
                row.mark('Отменено')
        for row in self.rows.values():
            row.remove.setEnabled(True)
        self.batch.deleteLater()
        self.batch=None
        self.refresh()
        if not cancelled:
            self.progress.setValue(100)
            self.percent.setText('100 %')
        text='Остановлено' if cancelled else 'Проверено' if self.page==1 else 'Обработка завершена'
        if len(self.active)==1 and self.done:
            text=self.active[0].diagnostic.status
        else:
            text+=f'  ·  {len(self.done)} из {len(self.active)}'
            if self.page>1:
                text+=f'  ·  Сохранено {self.success}'
        self.message.setText(text)
        self.metrics.setText('Нажмите «Отчёт» у файла для просмотра диагностики и методов восстановления.')
        if self.smoke:
            QApplication.exit(0 if self.success==len(self.active) else 6)
        elif self.closing:
            self.close()

    def show_report(self,row):
        if not row.diagnostic:
            return
        dlg=QDialog(self)
        dlg.setWindowTitle('Локальный отчёт')
        dlg.resize(735,580)
        b=layout(dlg,True,20,12)
        b.addWidget(label(row.diagnostic.status,'head'))
        b.addWidget(ShortLabel(str(row.path),'sub'))
        txt=QPlainTextEdit()
        txt.setReadOnly(True)
        txt.setPlainText(smart.summary(row.diagnostic) if getattr(self,'simple',False) else row.diagnostic.report)
        b.addWidget(txt,1)
        actions=layout(gap=8)
        if getattr(self,'simple',False):
            more=button('Показать подробности')
            more.setCheckable(True)
            def toggle(visible):
                txt.setPlainText(row.diagnostic.report if visible else smart.summary(row.diagnostic))
                more.setText('Краткий итог' if visible else 'Показать подробности')
            more.toggled.connect(toggle)
            actions.addWidget(more)
        export=button('Экспорт отчёта диагностики')
        export.setToolTip('Сохранить технический журнал без видео. Проверьте текст перед передачей другим людям.')
        def save():
            name,_=QFileDialog.getSaveFileName(dlg,'Экспорт диагностики',str((self.folder or row.path.parent)/(row.path.stem+'_диагностика.txt')),'Текст (*.txt)',options=QFileDialog.DontResolveSymlinks)
            if name:
                try:
                    from pathlib import Path
                    file=Path(name)
                    if ':' in str(name)[2:] or file.suffix.lower()!='.txt':raise e.Failure('Недопустимое имя.')
                    e.local(file.parent)
                    import adaptive
                    with file.open('x',encoding='utf-8-sig') as dst:dst.write(adaptive.redact(row.diagnostic.report,row.path,row.output))
                    export.setText('Сохранено')
                except (OSError,e.Failure):export.setText('Нужно новое имя .txt')
        export.clicked.connect(save)
        actions.addWidget(export)
        actions.addStretch()
        b.addLayout(actions)
        close=button('Закрыть','primary')
        close.clicked.connect(dlg.accept)
        b.addWidget(close,0,Qt.AlignRight)
        dlg.exec()
        dlg.deleteLater()


if __name__=='__main__':
    import sys
    sys.modules.setdefault('suite',sys.modules[__name__])
    from simple import Launcher
    raise SystemExit(main(Launcher))
