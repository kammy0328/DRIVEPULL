import sys, os
from PySide6.QtGui import *; from PySide6.QtCore import *; from PySide6.QtWidgets import *
app=QApplication([]); tag=sys.argv[1]
print("platform", app.platformName(), "malgun" , "Malgun Gothic" in QFontDatabase.families(), "dpr", app.primaryScreen().devicePixelRatio())
fam={}
for f in sorted(os.listdir("ft")):
    pre={"pt":"Pretendard","st":"SUIT","sy":"-"}[sys.argv[2][:2]]; ext="."+sys.argv[2][2:]
    if f.startswith(pre) and f.endswith(ext):
        i=QFontDatabase.addApplicationFont("ft/"+f); print(f, QFontDatabase.applicationFontFamilies(i))
which=sys.argv[2]
for f in list(os.listdir("ft")): pass
class W(QWidget):
    def __init__(s, rows):
        super().__init__(); s.rows=rows; s.resize(640, 62*len(rows)+10); s.setStyleSheet("background:#161616")
    def paintEvent(s,e):
        p=QPainter(s); p.fillRect(s.rect(), QColor("#161616"))
        for i,(lab,fn,h) in enumerate(s.rows):
            y=10+i*62
            a=QFont(fn); a.setPixelSize(13); a.setHintingPreference(h); p.setFont(a); p.setPen(QColor("#ececec"))
            p.drawText(10,y+14,"1113_전곡_스탭 전달용  업로드 가능_티저  최종 확인본.mp4  439.9 MB 다운로드 시작")
            b=QFont(a); b.setWeight(QFont.DemiBold); b.setPixelSize(16); p.setFont(b); p.drawText(10,y+36,"폴더 구조 유지 띄어쓰기 불러오기")
            p.setFont(a); p.setPen(QColor("#969696")); p.drawText(300,y+36,lab)
rows=[]
N=QFont.PreferNoHinting; D=QFont.PreferDefaultHinting; V=QFont.PreferVerticalHinting
if which=="sys": rows=[("Malgun default","Malgun Gothic",D),("Malgun nohint","Malgun Gothic",N)]
w=None
name={"pt":"Pretendard","st":"SUIT","sys":None}[which[:2] if which!="sys" else "sys"]
if name: rows=[(f"{which} default",name,D),(f"{which} vertical",name,V),(f"{which} nohint",name,N)]
w=W(rows); w.show(); app.processEvents(); w.grab().save(f"out/{tag}_{which}.png")
