import tkinter as tk
from tkinter import ttk


class ModalWindow(tk.Toplevel):
    def __init__(self, parent, title, release_previous_grab=False):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.previous_grab = self.grab_current() if release_previous_grab else None
        if self.previous_grab:
            self.previous_grab.grab_release()
        self.grab_set()
        self.resizable(True, True)

        host = ttk.Frame(self)
        host.pack(fill="both", expand=True)
        self._scroll_canvas = tk.Canvas(host, highlightthickness=0, bg=self.cget("bg"))
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self._scroll_canvas.yview)
        self._scroll_canvas.configure(yscrollcommand=scrollbar.set)
        self._scroll_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.body = ttk.Frame(self._scroll_canvas, padding=14)
        self._body_window = self._scroll_canvas.create_window(
            (0, 0), window=self.body, anchor="nw"
        )
        self.body.bind("<Configure>", self._update_scrollregion, add="+")
        self._scroll_canvas.bind("<Configure>", self._resize_body, add="+")
        self.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self.bind("<Button-4>", self._on_mousewheel, add="+")
        self.bind("<Button-5>", self._on_mousewheel, add="+")
        self.after_idle(self.fit_to_screen)

    def _update_scrollregion(self, event=None):
        self._scroll_canvas.configure(scrollregion=self._scroll_canvas.bbox("all"))

    def _resize_body(self, event):
        content_height = self.body.winfo_reqheight()
        self._scroll_canvas.itemconfigure(
            self._body_window,
            width=max(1, event.width),
            height=max(event.height, content_height),
        )
        self.after_idle(self._update_scrollregion)

    def _on_mousewheel(self, event):
        first, last = self._scroll_canvas.yview()
        if last - first >= 0.999:
            return None
        if getattr(event, "num", None) == 4:
            direction = -1
        elif getattr(event, "num", None) == 5:
            direction = 1
        else:
            delta = getattr(event, "delta", 0)
            if not delta:
                return None
            direction = -1 if delta > 0 else 1
        self._scroll_canvas.yview_scroll(direction * 3, "units")
        return "break"

    def fit_to_screen(self):
        self.update_idletasks()
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        max_width = max(280, screen_width - 40)
        max_height = max(220, screen_height - 70)
        content_width = self.body.winfo_reqwidth() + 44
        content_height = self.body.winfo_reqheight() + 44
        width = min(max(self.winfo_width(), self.winfo_reqwidth(), content_width, 460), max_width)
        height = min(max(self.winfo_height(), self.winfo_reqheight(), content_height, 320), max_height)
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.update_idletasks()
        self._scroll_canvas.itemconfigure(
            self._body_window,
            width=max(1, self._scroll_canvas.winfo_width()),
            height=max(self._scroll_canvas.winfo_height(), self.body.winfo_reqheight()),
        )
        self._update_scrollregion()

    def field(self, row, label, value="", show=None):
        ttk.Label(self.body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=5)
        variable = tk.StringVar(value=str(value))
        options = {"textvariable": variable, "width": 42}
        if show is not None:
            options["show"] = show
        ttk.Entry(self.body, **options).grid(row=row, column=1, sticky="ew", pady=5)
        return variable

    def destroy(self):
        previous = self.previous_grab
        super().destroy()
        try:
            if previous and previous.winfo_exists():
                previous.grab_set()
        except tk.TclError:
            pass
