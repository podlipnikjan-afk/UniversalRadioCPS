"""Mreža kanalov z zamrznjenima številko in imenom."""
import tkinter as tk
from tkinter import ttk

from . import theme


class ChannelTable(ttk.Frame):
    def __init__(self, parent, columns, edit):
        super().__init__(parent)
        self.edit = edit
        self.marks = {}
        self.labels = {}
        self.columns = columns
        self.repaint_job = None
        self.fixed = self._tree(columns[:2])
        self.values = self._tree(columns[2:])
        self.parts = (self.fixed, self.values)
        self.vertical = ttk.Scrollbar(self, orient="vertical", command=self.values.yview)
        self.horizontal = ttk.Scrollbar(self, orient="horizontal", command=self.values.xview)
        self.fixed.grid(row=0, column=0, sticky="nsew")
        self.values.grid(row=0, column=1, sticky="nsew")
        self.vertical.grid(row=0, column=2, sticky="ns")
        self.horizontal.grid(row=1, column=1, sticky="ew")
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        self.fixed.configure(yscrollcommand=lambda first, last: self._yview(self.fixed, first, last))
        self.values.configure(yscrollcommand=lambda first, last: self._yview(self.values, first, last),
                              xscrollcommand=self._xview)
        for tree in self.parts:
            tree.bind("<<TreeviewSelect>>", lambda _event, tree=tree: self._mirror(tree))
            tree.bind("<Configure>", lambda _event: self.repaint())
            tree.bind("<Double-1>", lambda event, tree=tree: self._edit_at(tree, event))

    def _tree(self, columns):
        tree = ttk.Treeview(self, columns=[key for key, *_ in columns], show="headings", selectmode="browse")
        for key, label, width in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=width, stretch=False)
        return tree

    def _peer(self, tree):
        return self.values if tree is self.fixed else self.fixed

    def _mirror(self, tree):
        peer = self._peer(tree)
        selection = tree.selection()
        if selection != peer.selection():
            peer.selection_set(selection)
            if selection:
                peer.focus(selection[0])

    def _yview(self, tree, first, last):
        peer = self._peer(tree)
        if abs(peer.yview()[0] - float(first)) > 1e-8:
            peer.yview_moveto(first)
        self.vertical.set(first, last)
        self.repaint()

    def _xview(self, first, last):
        self.horizontal.set(first, last)
        self.repaint()

    def _edit_at(self, tree, event):
        item = tree.identify_row(event.y)
        column = tree.identify_column(event.x)
        if item and column and tree.identify_region(event.x, event.y) == "cell":
            self.edit(item, tree["columns"][int(column[1:]) - 1])
        return "break"

    def location(self, item, column):
        tree = self.fixed if column in self.fixed["columns"] else self.values
        tree.see(item)
        if not tree.bbox(item, column) or tree.bbox(item, column)[0] < 0:
            widths = [tree.column(key, "width") for key in tree["columns"]]
            start = sum(widths[:tree["columns"].index(column)])
            tree.xview_moveto(start / sum(widths))
            tree.update_idletasks()
        return tree, tree.bbox(item, column)

    def destroy(self):
        if self.repaint_job is not None:
            self.after_cancel(self.repaint_job)
        super().destroy()

    def fill(self, rows, marks):
        selected = self.values.selection()
        top = self.values.yview()[0]
        self.marks = marks
        for tree, columns in ((self.fixed, slice(0, 2)), (self.values, slice(2, None))):
            tree.delete(*tree.get_children())
            for item, values in rows:
                tree.insert("", "end", iid=item, values=values[columns])
            theme.stripe(tree)
            tree.yview_moveto(top)
            if selected and tree.exists(selected[0]):
                tree.selection_set(selected)
        self.repaint()

    def repaint(self):
        if self.repaint_job is None:
            self.repaint_job = self.after_idle(self._place_marks)

    def _place_marks(self):
        self.repaint_job = None
        remaining = self.labels
        self.labels = {}
        fixed_columns = set(self.fixed["columns"])
        widths = {tree: tree.winfo_width() for tree in self.parts}
        for cell, mark in self.marks.items():
            item, column = cell
            tree = self.fixed if column in fixed_columns else self.values
            box = tree.bbox(item, column) if tree.exists(item) else None
            if not box:
                continue
            x, y, width, height = box
            if x < 0 or y < 0 or x >= widths[tree]:
                continue
            previous = remaining.pop(cell, None)
            if previous is None:
                label = tk.Label(tree, anchor="w", padx=2, font=theme.FONTS["body"],
                                 background=theme.WARNING_SOFT)
                label.bind("<Button-1>", lambda _event, tree=tree, item=item: tree.selection_set(item))
                label.bind("<Double-1>", lambda _event, item=item, column=column: self.edit(item, column))
                label.bind("<MouseWheel>", lambda event, tree=tree: tree.yview_scroll(-event.delta // 120, "units"))
            else:
                label, old_box, old_mark = previous
            if previous is None or old_mark != mark:
                value, invalid = mark
                label.configure(text=value, foreground=theme.DANGER if invalid else theme.TEXT)
            if previous is None or old_box != box:
                label.place(x=x, y=y, width=width, height=height)
            self.labels[cell] = (label, box, mark)
        for label, _, _ in remaining.values():
            label.destroy()
        for tree in self.parts:
            for child in tree.winfo_children():
                if isinstance(child, ttk.Entry):
                    child.lift()
