"""파일 목록의 이름 열(작은 썸네일)과 정보 열(받음 표시)."""
from __future__ import annotations

import os

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QStyledItemDelegate, QStyleOptionViewItem

from . import style
from .grid import ITEM_ROLE, info_text

TW, TH = 48, 27          # 16:9
STATES = {"received": ("받음", style.OK), "changed": ("변경됨", style.WARN), "blocked": ("막힘", style.ERR)}


def state_of(it) -> str:
    return "blocked" if it.blocked else it.received


class NameDelegate(QStyledItemDelegate):
    """이름 앞에 작은 썸네일. 썸네일이 없으면 확장자."""

    def __init__(self, view, loader):
        super().__init__(view)
        self.loader = loader
        self.dpr = 2.0
        self.cache: dict[str, QIcon] = {}

    def clear(self):
        self.cache.clear()

    def initStyleOption(self, opt: QStyleOptionViewItem, idx):
        super().initStyleOption(opt, idx)
        it = idx.data(ITEM_ROLE)
        if it is None:
            return
        opt.features |= QStyleOptionViewItem.HasDecoration
        opt.decorationSize = QSize(TW + 6, TH)
        opt.icon = self._icon(it)

    def _icon(self, it) -> QIcon:
        img = None if it.is_folder else self.loader.get(it.id)
        key = "folder" if it.is_folder else it.id if img is not None \
            else "." + os.path.splitext(it.name)[1].lstrip(".").upper()[:4]
        ic = self.cache.get(key)
        if ic is None:
            if len(self.cache) > 1500:
                self.cache.clear()
            ic = self.cache[key] = QIcon(self._tile(img, key))
        return ic

    def _tile(self, img: QImage | None, key: str) -> QPixmap:
        d = self.dpr
        pm = QPixmap(int((TW + 6) * d), int(TH * d))
        pm.setDevicePixelRatio(d)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(0, 0, TW, TH)
        shape = QPainterPath()
        shape.addRoundedRect(r, 4, 4)
        if key == "folder":
            p.setPen(Qt.NoPen)
            x, w = (TW - 24) / 2, 24
            p.setBrush(QColor("#6e6e6e"))
            p.drawRoundedRect(QRectF(x, 4, 11, 8), 2, 2)
            p.setBrush(QColor("#9a9a9a"))
            p.drawRoundedRect(QRectF(x, 7, w, 16), 2.5, 2.5)
        else:
            p.fillPath(shape, QColor(style.WELL if img is not None else style.PANEL2))
            if img is not None:
                p.setClipPath(shape)
                k = min(TW / img.width(), TH / img.height())      # 세로 영상도 잘리지 않게 전체를 보여줌
                w, h = img.width() * k, img.height() * k
                p.drawImage(QRectF((TW - w) / 2, (TH - h) / 2, w, h),
                            img.scaled(int(w * d * 2), int(h * d * 2), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                f = p.font()
                f.setPixelSize(9)
                f.setBold(True)
                p.setFont(f)
                p.setPen(QColor(style.MUTED))
                p.drawText(r, Qt.AlignCenter, key[1:] or "파일")
        p.end()
        return pm


class InfoDelegate(QStyledItemDelegate):
    """상태 표시(받음, 변경됨, 막힘)와 해상도·길이."""

    def paint(self, p: QPainter, opt, idx):
        it = idx.siblingAtColumn(0).data(ITEM_ROLE)
        o = QStyleOptionViewItem(opt)
        self.initStyleOption(o, idx)
        o.text = ""
        o.widget.style().drawControl(o.widget.style().ControlElement.CE_ItemViewItem, o, p, o.widget)
        if it is None or it.is_folder:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        x = opt.rect.left() + 6
        st = STATES.get(state_of(it))
        if st:
            f = p.font()
            f.setPixelSize(11)
            p.setFont(f)
            w = p.fontMetrics().horizontalAdvance(st[0]) + 14
            r = QRectF(x, opt.rect.center().y() - 9, w, 19)
            c = QColor(st[1])
            c.setAlpha(34)
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(r, 9.5, 9.5)
            p.setPen(QColor(st[1]))
            p.drawText(r, Qt.AlignCenter, st[0])
            x += w + 8
        p.setFont(opt.font)
        p.setPen(QColor(style.MUTED))
        r = QRectF(x, opt.rect.top() - 1, max(0, opt.rect.right() - x - 4), opt.rect.height())
        p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft,
                   opt.fontMetrics.elidedText(info_text(it), Qt.ElideRight, int(r.width())))
        p.restore()
