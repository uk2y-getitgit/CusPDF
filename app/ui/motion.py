"""작업 중·끝남을 알리는 작은 움직임 (2026-11-12 사용자 요청).

- 빙글 도는 호: 변환·저장·원본 고치기처럼 기다려야 할 때
- 그려지는 체크: 끝났을 때 한 번
- 서서히 사라지기: 끝난 카드를 치울 때
윈도우 설정에서 '애니메이션 표시'를 끄면 움직이지 않고 바로 바뀐다.
"""

import ctypes

from PySide6.QtCore import (QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, QTimer,
                            QVariantAnimation)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

from app.ui.theme import COLOR


def animations_enabled() -> bool:
    """윈도우 '설정 › 접근성 › 시각 효과 › 애니메이션 효과'가 켜져 있는지."""
    try:
        value = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(value), 0)  # SPI_GETCLIENTAREAANIMATION
        return bool(value.value)
    except Exception:  # noqa: BLE001 — 알 수 없으면 켜진 것으로
        return True


class StatusMark(QWidget):
    """작업 상태 표시: busy(도는 파란 호) / done(초록 동그라미에 그려지는 체크)."""

    def __init__(self, size: int = 20, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.mode = "busy"
        self._angle = 0.0
        self._check = 1.0
        self._spin = QTimer(self, interval=16, timeout=self._turn)
        self._draw = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=320)
        self._draw.setEasingCurve(QEasingCurve.OutCubic)
        self._draw.valueChanged.connect(self._set_check)

    def busy(self) -> None:
        self.mode = "busy"
        self._draw.stop()
        if animations_enabled():
            self._spin.start()
        self.update()

    def done(self) -> None:
        self.mode = "done"
        self._spin.stop()
        if animations_enabled():
            self._draw.start()
        else:
            self._check = 1.0
        self.update()

    def stop(self) -> None:
        self._spin.stop()
        self._draw.stop()

    def _turn(self) -> None:
        self._angle = (self._angle + 6) % 360   # 1초에 한 바퀴쯤
        self.update()

    def _set_check(self, value) -> None:
        self._check = float(value)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        if self.mode == "busy":
            p.setPen(QPen(QColor(COLOR["primary_soft"]), 2.5))
            p.drawEllipse(r)
            pen = QPen(QColor(COLOR["primary"]), 2.5)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawArc(r, int(-self._angle * 16), 100 * 16)
            return
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(COLOR["success"]))
        p.drawEllipse(r)
        c, s = r.center(), r.width() / 16
        points = [c + QPointF(-4.2 * s, 0.2 * s), c + QPointF(-1.2 * s, 3.2 * s), c + QPointF(4.4 * s, -3.0 * s)]
        path = QPainterPath(points[0])
        path.lineTo(points[1])
        path.lineTo(points[2])
        pen = QPen(QColor(COLOR["white"]), 2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        # 체크를 왼쪽 아래에서 오른쪽 위로 그려 나간다
        length = path.length() * self._check
        part = QPainterPath(points[0])
        if length > 0:
            steps = 24
            for i in range(1, steps + 1):
                t = path.percentAtLength(length * i / steps)
                part.lineTo(path.pointAtPercent(min(t, 1.0)))
        p.drawPath(part)


def fade_out(widget: QWidget, after_ms: int = 0, duration: int = 260) -> None:
    """after_ms 뒤에 서서히 사라지고 숨긴다. 그 사이 다시 쓰이면(show_*) 취소된다."""
    def run() -> None:
        if not widget.isVisible() or getattr(widget, "_fade_token", None) != token:
            return
        if not animations_enabled():
            widget.hide()
            return
        effect = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", widget, duration=duration, startValue=1.0, endValue=0.0)

        def finished() -> None:
            if getattr(widget, "_fade_token", None) == token:
                widget.hide()
            widget.setGraphicsEffect(None)
        anim.finished.connect(finished)
        anim.start(QPropertyAnimation.DeleteWhenStopped)
    token = object()
    widget._fade_token = token
    QTimer.singleShot(after_ms, run)


def cancel_fade(widget: QWidget) -> None:
    widget._fade_token = None
    widget.setGraphicsEffect(None)
