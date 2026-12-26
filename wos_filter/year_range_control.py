"""One dual-handle year range with editable start and end fields."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from . import ui_theme as ui
from .year_filter import parse_year_range


class YearRangeControl(ttk.Frame):
    def __init__(self, parent, start, end, *, on_apply, label="年份范围", enabled=None):
        super().__init__(parent)
        self.variables = (start, end)
        self.enabled = enabled
        self.bounds = None
        self.active = None
        self._other_year = None
        self._track_width = 116
        self.columnconfigure(3, weight=1)
        ttk.Label(self, text=label).grid(row=0, column=0, padx=(0, 9))
        ttk.Label(self, text="起始").grid(row=0, column=1)
        self.track = tk.Canvas(self, width=136, height=25, bg=ui.SURFACE, highlightthickness=0)
        self.track.grid(row=0, column=3, sticky="ew", padx=8)
        self._rail = self.track.create_line(0, 0, 0, 0, fill="#B9CDCA", width=3, capstyle="round")
        self._selection = self.track.create_line(0, 0, 0, 0, fill=ui.ACCENT, width=4,
                                                 capstyle="round", state="hidden")
        self._handles = tuple(
            self.track.create_oval(0, 0, 0, 0, fill=ui.SURFACE, outline=ui.ACCENT_HOVER, width=2, state="hidden")
            for _ in range(2)
        )
        ttk.Label(self, text="截止").grid(row=0, column=4)
        for col, variable in ((2, start), (5, end)):
            entry = ttk.Entry(self, width=6, justify="center", textvariable=variable)
            entry.grid(row=0, column=col, padx=4)
            entry.bind("<Return>", self._commit)
            variable.trace_add("write", self._redraw)
        self.range_text = tk.StringVar(value="无年份数据")
        ttk.Label(self, textvariable=self.range_text, style="Hint.TLabel", width=14,
                  anchor="center").grid(row=0, column=6)
        self.apply_button = ttk.Button(self, text="应用年份", command=on_apply)
        self.apply_button.grid(row=0, column=7, padx=(4, 0))
        self.track.bind("<Configure>", self._resize_track)
        self.track.bind("<Button-1>", self._press)
        self.track.bind("<B1-Motion>", self._drag)
        self.track.bind("<ButtonRelease-1>", self._release)

    def set_bounds(self, bounds):
        if self.bounds != bounds:
            self.active = None
        self.bounds = bounds
        self.range_text.set(f"数据 {bounds[0]}–{bounds[1]}" if bounds and bounds[0] != bounds[1]
                            else f"数据 {bounds[0]}" if bounds else "无年份数据")
        self.track.configure(cursor="hand2" if bounds and bounds[0] != bounds[1] else "")
        for item in (self._selection, *self._handles):
            self.track.itemconfigure(item, state="normal" if bounds else "hidden")
        self._redraw()

    def _ends(self):
        low, high = self.bounds
        try:
            start, end = parse_year_range(*(value.get() for value in self.variables))
        except ValueError:
            return low, high
        return max(low, min(high, start or low)), max(low, min(high, end or high))

    def _width(self):
        return self._track_width

    def _x(self, year):
        low, high = self.bounds
        return 10 + self._width() * ((year - low) / (high - low) if high != low else .5)

    def _redraw(self, *_):
        if self.bounds is not None and self.active is None:
            self._position_handles(*map(self._x, self._ends()))

    def _position_handles(self, left, right):
        self.track.coords(self._selection, left, 12, right, 12)
        for item, x in zip(self._handles, (left, right)):
            self.track.coords(item, x - 5, 7, x + 5, 17)

    def _resize_track(self, event):
        self._track_width = max(1, event.width - 20)
        self.track.coords(self._rail, 10, 12, 10 + self._width(), 12)
        self._redraw()

    def _press(self, event):
        if self.bounds is None or self.bounds[0] == self.bounds[1] or (self.enabled and not self.enabled()):
            return
        ends = self._ends()
        left, right = map(self._x, ends)
        self.active = 0 if (event.x <= left if left == right
                            else abs(event.x - left) <= abs(event.x - right)) else 1
        self._other_year = ends[1 - self.active]
        self._drag(event)

    def _drag(self, event):
        if self.active is None:
            return
        low, high = self.bounds
        other_x = self._x(self._other_year)
        x = max(10, min(10 + self._width(), event.x))
        if self.active == 0:
            x = min(x, other_x)
            self._position_handles(x, other_x)
        else:
            x = max(x, other_x)
            self._position_handles(other_x, x)
        value = str(round(low + (high - low) * (x - 10) / self._width()))
        variable = self.variables[self.active]
        if variable.get() != value:
            variable.set(value)

    def _release(self, event):
        if self.active is not None:
            self._drag(event)
            self.active = None
            self._redraw()

    def _commit(self, _event):
        self.apply_button.invoke()
        return "break"
