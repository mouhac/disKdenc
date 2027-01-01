"""Petits éléments d'interface réutilisés par tous les écrans."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import icons, theme


def restyle(widget: QWidget) -> None:
    """À appeler après avoir changé une propriété utilisée par la feuille de style."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def label(text: str = "", role: str | None = None, wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if role:
        lab.setProperty("role", role)
    lab.setWordWrap(wrap)
    return lab


def button(text: str, variant: str = "secondary", icon_name: str | None = None,
           icon_color: str | None = None, icon_size: int = 18) -> QPushButton:
    btn = QPushButton(text)
    btn.setProperty("variant", variant)
    btn.setCursor(Qt.PointingHandCursor)
    if icon_name:
        btn.setIcon(icons.icon(icon_name, icon_color or theme.INK, icon_size))
        btn.setIconSize(QSize(icon_size, icon_size))
    return btn


def icon_tile(name: str, fg: str, bg: str, size: int = 50, icon_size: int = 26,
              radius: int = 14, stroke: float = 1.8) -> QLabel:
    tile = QLabel()
    tile.setFixedSize(size, size)
    tile.setAlignment(Qt.AlignCenter)
    tile.setStyleSheet(f"background: {bg}; border-radius: {radius}px;")
    tile.setPixmap(icons.pixmap(name, fg, icon_size, stroke))
    return tile


def badge(text: str, fg: str, bg: str) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet(f"background: {bg}; color: {fg}; border-radius: 11px; padding: 4px 11px;"
                      " font-size: 12px; font-weight: 800;")
    lab.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return lab


def dot(color: str, size: int = 8) -> QLabel:
    lab = QLabel()
    lab.setFixedSize(size, size)
    lab.setStyleSheet(f"background: {color}; border-radius: {size // 2}px;")
    return lab


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


class Card(QFrame):
    def __init__(self, padding: int = 24, spacing: int = 16, horizontal: bool = False,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("card", True)
        self.lay = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        self.lay.setContentsMargins(padding, padding, padding, padding)
        self.lay.setSpacing(spacing)


class ScrollPage(QScrollArea):
    """Une page qui défile, avec une colonne de contenu."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        content.setObjectName("page")
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(36, 28, 36, 36)
        self.body.setSpacing(22)
        self.setWidget(content)


class ElidedLabel(QLabel):
    """Texte raccourci au milieu (« Documents/…/fichier.txt ») si la place manque."""

    def __init__(self, text: str = "", role: str | None = "mono"):
        super().__init__()
        if role:
            self.setProperty("role", role)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(80)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._elide()

    def setFixedWidth(self, w: int) -> None:
        super().setFixedWidth(w)
        # Empêche QHBoxLayout d'allouer 0 px à un ElidedLabel à largeur fixe.
        self.setSizePolicy(QSizePolicy.Fixed, self.sizePolicy().verticalPolicy())
        self._elide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange, QEvent.Polish):
            self._elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        width = max(self.width(), self.minimumWidth(), 80)
        super().setText(self.fontMetrics().elidedText(self._full, Qt.ElideMiddle, width))

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(min(self.fontMetrics().horizontalAdvance(self._full) + 4, 600), hint.height())


class Bar(QWidget):
    """Barre de remplissage arrondie (espace disque, progression d'une étape)."""

    def __init__(self, fraction: float = 0.0, color: str | None = None, track: str | None = None,
                 height: int = 8):
        super().__init__()
        self.fraction, self.color, self.track = fraction, color or theme.BLUE, track or theme.TRACK
        self.setFixedHeight(height)

    def set_fraction(self, fraction: float) -> None:
        self.fraction = max(0.0, min(1.0, fraction))
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        radius = self.height() / 2
        painter.setBrush(QColor(self.track))
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        if self.fraction > 0:
            width = max(self.height(), self.width() * self.fraction)
            painter.setBrush(QColor(self.color))
            painter.drawRoundedRect(QRectF(0, 0, width, self.height()), radius, radius)


class Ring(QWidget):
    """Anneau de progression avec un pourcentage au centre."""

    def __init__(self, size: int = 220, thickness: int = 16):
        super().__init__()
        self.setFixedSize(size, size)
        self.thickness = thickness
        self.value = 0.0
        self.color = theme.BLUE
        self.caption = ""

    def set_value(self, value: float, caption: str = "", color: str | None = None) -> None:
        self.value = max(0.0, min(1.0, value))
        self.caption = caption
        if color:
            self.color = color
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        margin = self.thickness / 2 + 2
        rect = QRectF(margin, margin, self.width() - 2 * margin, self.height() - 2 * margin)
        pen = QPen(QColor(theme.TRACK), self.thickness)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, 0, 360 * 16)
        if self.value > 0:
            pen.setColor(QColor(self.color))
            painter.setPen(pen)
            painter.drawArc(rect, 90 * 16, -int(self.value * 360 * 16))

        painter.setPen(QColor(theme.INK))
        font = self.font()
        font.setPixelSize(44)
        font.setWeight(font.Weight.ExtraBold)
        painter.setFont(font)
        top = QRectF(0, self.height() / 2 - 40, self.width(), 52)
        painter.drawText(top, Qt.AlignCenter, f"{int(self.value * 100)} %")
        font.setPixelSize(13)
        font.setWeight(font.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(theme.MUTED))
        painter.drawText(QRectF(12, self.height() / 2 + 14, self.width() - 24, 24), Qt.AlignCenter, self.caption)


class ClickableFrame(QFrame):
    clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class FlowLayout(QLayout):
    """Dispose les éléments en lignes, et passe à la ligne quand la place manque."""

    def __init__(self, parent: QWidget | None = None, hspacing: int = 16, vspacing: int = 16):
        super().__init__(parent)
        self._items = []
        self._h, self._v = hspacing, vspacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _layout(self, rect: QRect, apply: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_height = eff.x(), eff.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > eff.right() + 1 and line_height > 0:
                x, y = eff.x(), y + line_height + self._v
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._h
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.bottom()


class FlowWidget(QWidget):
    """Conteneur avec FlowLayout qui adapte proprement sa hauteur dans un QVBoxLayout / ScrollPage."""

    def __init__(self, hspacing: int = 10, vspacing: int = 10, parent: QWidget | None = None):
        super().__init__(parent)
        self.flow = FlowLayout(self, hspacing, vspacing)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def addWidget(self, widget: QWidget) -> None:
        self.flow.addWidget(widget)
