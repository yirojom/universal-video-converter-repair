from PySide6.QtCore import Qt, QPointF, QRectF, QSize
from PySide6.QtGui import QIcon, QPainter, QPainterPath, QPen, QColor, QPixmap, QLinearGradient
from PySide6.QtWidgets import (QLabel, QPushButton, QComboBox, QFrame, QVBoxLayout, QHBoxLayout,
                               QWidget, QSizePolicy)

GREEN = '#64e6c1'
MUTED = '#9caabc'
STYLE = """
QWidget { color:#f1f5fa; font-family:"Segoe UI"; font-size:14px; }
QWidget#main, QMessageBox { background:#10141c; }
QFrame#card { background:#191f2a; border:1px solid #293242; border-radius:17px; }
QFrame#drop { background:#151c26; border:1px dashed #3f5363; border-radius:13px; }
QFrame#drop[drag="true"] {background:#16322f;border:2px dashed #64e6c1;}
QLabel#title {font-size:23px;font-weight:700;}
QLabel#head {font-size:18px;font-weight:600;}
QLabel#sub {font-size:13px;color:#a6b3c5;}
QLabel#muted {color:#a6b3c5;}
QLabel#value {font-weight:600;}
QLabel#count {color:#81ead0;background:#203d39;border-radius:10px;padding:2px 9px;font-size:13px;font-weight:600;}
QLabel#local {color:#a2e3d3;font-size:13px;}
QLabel#percent {color:#64e6c1;font-size:18px;font-weight:600;}
QPushButton, QComboBox {background:#293344; border:1px solid #354153; padding:0 12px; min-height:36px;border-radius:9px;}
QPushButton {font-weight:600;}
QPushButton:hover, QComboBox:hover {background:#334156;border-color:#516179;}
QPushButton:pressed {background:#1b2735;}
QPushButton:focus, QComboBox:focus {border-color:#64e6c1;}
QPushButton#primary, QPushButton#start {background:#64e6c1;color:#09241e;border:0;padding:0 20px;min-height:42px;}
QPushButton#start {min-height:50px;font-size:16px;}
QPushButton#primary:hover, QPushButton#start:hover {background:#88f5d6;}
QPushButton#primary:pressed, QPushButton#start:pressed {background:#43caa5;}
QPushButton:disabled,QPushButton#start:disabled,QComboBox:disabled {color:#7d8b9e;background:#242d3a;border-color:#2c3542;}
QPushButton#text,QPushButton#del {background:transparent;color:#a6b3c5;border:0;padding:0 5px;min-height:30px;font-weight:400;}
QPushButton#text:hover,QPushButton#del:hover {background:#36313d;color:#ffa6a6;}
QPushButton#text:disabled {color:#677487;}
QPushButton#tip {color:#80ead0;background:#193532;border:0;font-size:13px;min-height:32px;}
QPushButton#tip:hover {background:#204841;}
QPushButton#tip:checked {background:#23614e;color:#b5ffe4;border:1px solid #53b497;}
QPushButton#cancel {background:#482a34;color:#ffafaf;border:1px solid #7e434c;min-height:48px;font-size:16px;}
QComboBox {background:#111822; padding-right:24px;}
QComboBox::drop-down {width:0;border:0;}
QComboBox QAbstractItemView {background:#222c3a;border:1px solid #455163;selection-background-color:#35514f;outline:0;padding:4px;}
QComboBox QAbstractItemView::item {min-height:30px;}
QScrollArea, QWidget#rows {border:0;background:transparent;}
QFrame#row {background:#202938;border-radius:10px;}
QFrame#line {background:#303948;}
QScrollBar:vertical {width:8px;background:transparent;}
QScrollBar::handle:vertical {background:#455367;min-height:32px;border-radius:4px;}
QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical {height:0;}
QProgressBar {background:#313b4b;border:0;border-radius:4px;max-height:8px;min-height:8px;}
QProgressBar::chunk {background:#64e6c1;border-radius:4px;}
QToolTip {color:#ecf0f7;background:#253043;border:1px solid #486077;padding:5px;}
"""

def symbol(name,size=20,color=GREEN):
    pix = QPixmap(size*2,size*2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size/12,size/12)
    def pen(c,width=1.65):
        p.setPen(QPen(QColor(c),width,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin))
    def path(*coords,fill=None):
        d = QPainterPath(QPointF(*coords[0]))
        for pt in coords[1:]:
            d.lineTo(*pt)
        if fill:
            d.closeSubpath()
            p.fillPath(d,QColor(fill))
        else:
            p.drawPath(d)
    pen(color)
    if name=='logo':
        g=QLinearGradient(2,0,20,24)
        g.setColorAt(0,QColor('#8af6cd'))
        g.setColorAt(1,QColor('#38c7be'))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawRoundedRect(QRectF(0,0,24,24),6.2,6.2)
        path((6.3,5.4),(16.4,12),(6.3,18.6),fill='#10242b')
        pen('#10242b',1.8)
        path((13.5,6.3),(19.2,12),(13.5,17.7))
    elif name=='plus':
        path((5,12),(19,12))
        path((12,5),(12,19))
    elif name=='close':
        path((6,6),(18,18))
        path((6,18),(18,6))
    elif name=='folder':
        path((2,18),(2,6),(3,5),(9,5),(11,7),(20,7),(22,9),(22,18),(21,19),(3,19),(2,18))
        path((2,10),(22,10))
    elif name=='shield':
        path((12,2),(21,6),(20,14),(17,19),(12,22),(7,19),(4,14),(3,6),(12,2))
        path((8,12),(11,15),(16,9))
    elif name=='play':
        path((6,3),(20,12),(6,21),fill=color)
    elif name=='video':
        p.drawRoundedRect(QRectF(2,4,20,16),3,3)
        path((10,8),(16,12),(10,16),fill=color)
    elif name=='stack':
        pen('#468478',.55)
        p.setBrush(QColor('#1e3537'))
        p.translate(12,12)
        p.rotate(-12)
        p.drawRoundedRect(QRectF(-10,-8,17,14),2,2)
        p.rotate(12)
        p.translate(-12,-12)
        pen(color,.65)
        p.setBrush(QColor('#203d3d'))
        p.drawRoundedRect(QRectF(4,6,18,14),2.3,2.3)
        path((11,9.5),(16.4,13),(11,16.5),fill=color)
    p.end()
    pix.setDevicePixelRatio(2)
    return pix


def layout(parent=None,vertical=False,pad=0,gap=10):
    box=(QVBoxLayout if vertical else QHBoxLayout)(parent)
    box.setContentsMargins(pad,pad,pad,pad)
    box.setSpacing(gap)
    return box


def card(name='card'):
    w=QFrame()
    w.setObjectName(name)
    return w


def label(text='',style=''):
    l=QLabel(text)
    l.setTextFormat(Qt.PlainText)
    l.setObjectName(style)
    return l


class ShortLabel(QLabel):
    def __init__(self,text='',style=''):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setObjectName(style)
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.setText(text)

    def setText(self,text):
        self.raw=text
        self.setToolTip(text)
        self.fit()

    def fit(self):
        super().setText(self.fontMetrics().elidedText(self.raw,Qt.ElideMiddle,max(1,self.width())))

    def resizeEvent(self,event):
        self.fit()
        super().resizeEvent(event)


def button(text,style='',icon='',color=GREEN):
    b=QPushButton(text)
    b.setObjectName(style)
    b.setCursor(Qt.PointingHandCursor)
    if icon:
        b.setIcon(QIcon(symbol(icon,18,color)))
        b.setIconSize(QSize(18,18))
    return b


class Combo(QComboBox):
    def __init__(self,choices):
        super().__init__()
        self.addItems(list(choices))
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)

    def paintEvent(self,event):
        super().paintEvent(event)
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(MUTED),1.6,Qt.SolidLine,Qt.RoundCap))
        x,y=self.width()-18,self.height()//2
        p.drawLine(x-4,y-2,x,y+2)
        p.drawLine(x,y+2,x+4,y-2)
        p.end()

    def wheelEvent(self,event):
        event.ignore()


class Row(QFrame):
    def __init__(self,path):
        super().__init__()
        self.setObjectName('row')
        self.path=path
        self.media=None
        self.output=None
        b=layout(self,pad=10)
        icon=label()
        icon.setPixmap(symbol('video',26))
        b.addWidget(icon)
        col=layout(vertical=True,gap=3)
        self.name=ShortLabel(path.name,'value')
        self.name.setToolTip(str(path))
        self.desc=ShortLabel(str(path.parent),'sub')
        col.addWidget(self.name)
        col.addWidget(self.desc)
        b.addLayout(col,1)
        self.status=label('Анализ…','sub')
        b.addWidget(self.status)
        self.reveal=button('','del','folder',GREEN)
        self.reveal.setFixedWidth(30)
        self.reveal.setToolTip('Открыть папку результата')
        self.reveal.setAccessibleName('Открыть папку результата')
        self.reveal.hide()
        b.addWidget(self.reveal)
        self.remove=button('','del','close',MUTED)
        self.remove.setFixedWidth(30)
        self.remove.setToolTip('Убрать из очереди')
        self.remove.setAccessibleName('Убрать из очереди')
        b.addWidget(self.remove)

    def mark(self,text,color=MUTED,detail=''):
        self.status.setText(text)
        self.status.setStyleSheet('color:'+color)
        self.status.setToolTip(detail)
        if detail:
            self.desc.setText(detail.splitlines()[0])
            self.desc.setToolTip(detail)

    def describe(self):
        m=self.media
        if m:
            w,h=(m.height,m.width) if m.rotated else (m.width,m.height)
            self.desc.setText(f'{m.video.upper()}  ·  {w}×{h}  ·  {m.fps:.3g} кадр/с  ·  {m.size/2**20:.1f} МБ')
