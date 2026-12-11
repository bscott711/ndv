from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from rendercanvas import BaseRenderCanvas

# Strong references to the pending `destroyed` slots of live Qt canvases.  See the
# comment in `QRenderWidget.__init__`.
_DESTROYED_SLOTS: "set[Callable[..., None]]" = set()


def rendercanvas_class() -> "type[BaseRenderCanvas]":
    from ndv.views._app import GuiFrontend, gui_frontend

    frontend = gui_frontend()
    if frontend == GuiFrontend.QT:
        import weakref

        import rendercanvas.qt
        from qtpy.QtCore import QSize

        class QRenderWidget(rendercanvas.qt.QRenderWidget):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                # Deleting a parent deletes this widget without a close event, so
                # nothing calls `close()` and the canvas stays registered in
                # rendercanvas' loop (kept alive by its pygfx renderer).  At app quit
                # the loop then closes it and raises "wrapped C/C++ object of type
                # QRenderWidget has been deleted".  When Qt destroys the widget, mark
                # the canvas closed: the loop then skips it and rendercanvas runs its
                # own `close()` later (`get_canvases(close_closed=True)`), which
                # unregisters it without touching the dead C++ object.  Don't call
                # `close()` here: `destroyed` fires inside the C++ destructor and
                # `close()` would release the wgpu context right there.
                ref = weakref.ref(self)

                def _on_destroyed(*_: object) -> None:
                    _DESTROYED_SLOTS.discard(_on_destroyed)
                    if (cv := ref()) is not None:
                        cv._is_closed = True

                # sip exposes the slot to the garbage collector only through this
                # widget, so a slot that holds state (a closure) looks like part of
                # the widget's garbage cycle: the GC clears it before the widget's
                # C++ destructor emits `destroyed`, and calling it then crashes
                # natively.  Keep it reachable from here until it has run.
                _DESTROYED_SLOTS.add(_on_destroyed)
                self.destroyed.connect(_on_destroyed)

            def sizeHint(self) -> QSize:
                return QSize(self.width(), self.height())

            def keyPressEvent(self, event: Any) -> None:
                super().keyPressEvent(event)
                event.ignore()  # pass event to parent for global shortcuts

            def keyReleaseEvent(self, event: Any) -> None:
                super().keyReleaseEvent(event)
                event.ignore()  # pass event to parent for global shortcuts

        return QRenderWidget

    if frontend == GuiFrontend.JUPYTER:
        import rendercanvas.jupyter

        class JupyterRenderCanvas(rendercanvas.jupyter.JupyterRenderCanvas):
            def get_frame(self) -> Any:
                # Workaround for async GPU readback in rendercanvas:
                # _time_to_draw() calls _draw_and_present(force_sync=False),
                # which may complete the present asynchronously, meaning
                # _last_image still holds the previous frame when get_frame()
                # returns. Force a synchronous present so the returned image
                # is always up-to-date.
                self._process_events()
                self._draw_and_present(force_sync=True)
                return self._last_image

        return JupyterRenderCanvas
    if frontend == GuiFrontend.WX:
        import rendercanvas.wx
        import wx

        class WxRenderWidget(rendercanvas.wx.WxRenderWidget):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                # wx.Window requires a parent on macOS to avoid segfaults.
                # Create a temporary hidden frame if no parent is provided,
                # which will be destroyed when the widget is reparented.
                if "parent" not in kwargs and (not args or args[0] is None):
                    kwargs["parent"] = parent = wx.Frame(None)
                    parent.Hide()
                super().__init__(*args, **kwargs)

            def _rc_close(self) -> None:
                # Guard against accessing self.Parent on a deleted C++ object
                try:
                    super()._rc_close()
                except RuntimeError:
                    self._is_closed = True

        return WxRenderWidget

    raise ValueError(f"Unsupported frontend: {frontend}")  # pragma: no cover
