"""MediGuide demo window: the chat that opens when someone asks for the robot.

Run:  python mediguide_demo.py
Press F2 (or the button) to simulate "a person is waiting".
mediguide_camera.py opens it from the camera instead. On the robot, mediguide_robot.py shows
the same visit on a web page.

What happens in a visit is in visits.py; this file is only the laptop's window.
"""
import tkinter as tk

from llm import config
from visits import READ_SECONDS, UI, VOICE_LINE, Visits, saved_log, ui   # noqa: F401 (used by tests and mediguide_camera.py)


class App(Visits):
    def __init__(self):
        self.root = root = tk.Tk()
        root.title("MediGuide")
        root.geometry("800x480")        # the 5-inch screen size
        root.configure(bg="black")
        root.bind("<F2>", lambda e: self.person_request())
        root.bind("<F11>", lambda e: root.attributes("-fullscreen", not root.attributes("-fullscreen")))
        root.bind("<Escape>", lambda e: self.quit())
        root.protocol("WM_DELETE_WINDOW", self.quit)
        super().__init__()

        # card: idle face, destination, emergency
        self.card = tk.Frame(root, bg="black")
        self.card_title = tk.Label(self.card, font=("Segoe UI", 40, "bold"), fg="white", bg="black",
                                   wraplength=760, justify="center")
        self.card_body = tk.Label(self.card, font=("Segoe UI", 20), fg="white", bg="black",
                                  wraplength=740, justify="center")
        self.card_title.pack(expand=True, pady=(30, 5))
        self.card_body.pack(expand=True, pady=(0, 10))
        self.sim = tk.Button(self.card, text="Simulate: someone is waiting (F2)",
                             command=self.person_request)
        self.home_button = tk.Button(self.card, text="The way is clear: go home", font=("Segoe UI", 20),
                                     command=self.go_home_pressed.set)

        # chat: MediGuide and Patient lines, and a box to type in
        bg = "#101820"
        self.chat = tk.Frame(root, bg=bg)
        tk.Label(self.chat, text="MediGuide", font=("Segoe UI", 18, "bold"),
                 fg="#4fc3f7", bg=bg).pack(anchor="w", padx=12, pady=(8, 0))
        self.text = tk.Text(self.chat, wrap="word", font=("Segoe UI", 16), bg=bg, fg="white",
                            bd=0, state="disabled", height=10)
        self.text.pack(fill="both", expand=True, padx=12, pady=6)
        self.text.tag_configure("MediGuide", foreground="#4fc3f7")
        self.text.tag_configure("Patient", foreground="#ffffff")
        self.text.tag_configure("System", foreground="#ef9a9a")
        self.voice_line = tk.Label(self.chat, font=("Segoe UI", 14), fg="#ffd54f", bg=bg, anchor="w")
        self.voice_line.pack(fill="x", padx=12)
        bar = tk.Frame(self.chat, bg=bg)
        bar.pack(fill="x", padx=12, pady=(0, 10))
        typed = tk.StringVar(root)
        typed.trace_add("write", self.on_typed)      # keys, paste or an on-screen keyboard
        self.entry = tk.Entry(bar, font=("Segoe UI", 18), textvariable=typed)
        self.entry.typed = typed
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self.on_send)
        tk.Button(bar, text="Send", font=("Segoe UI", 14), command=self.on_send).pack(side="left", padx=(8, 0))
        self.mic_button = tk.Button(bar, text="Speak", font=("Segoe UI", 14), width=6, command=self.on_mic)
        if config.LISTEN:
            self.mic_button.pack(side="left", padx=(8, 0))

    # ---- screens ----
    def _show(self, frame):
        self.card.pack_forget()
        self.chat.pack_forget()
        frame.pack(fill="both", expand=True)

    def show_card(self, title, body="", color="black"):
        self.card.configure(bg=color)
        self.card_title.configure(text=title, bg=color)
        self.card_body.configure(text=body, bg=color)
        self.sim.pack_forget()
        self.home_button.pack_forget()
        self._show(self.card)

    def show_idle_screen(self):
        self.show_card("Hello! :)", "Waiting for someone...", "black")
        self.sim.pack(pady=10)

    def show_home_help(self):
        self.show_card("I can't get back to reception", "Staff: please check my way, then press the button.",
                       "#e65100")
        self.home_button.pack(pady=20)

    def show_chat(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self.entry.delete(0, "end")     # nothing left over from the last person
        self._show(self.chat)

    def add(self, who, text):
        self.text.configure(state="normal")
        self.text.insert("end", f"{who}: {text}\n\n", who)
        self.text.see("end")
        self.text.configure(state="disabled")

    def show_voice_line(self, line, state):
        self.voice_line.configure(text=line)
        self.mic_button.configure(text="Stop" if state in ("listening", "missed", "hearing", "reading") else "Speak")

    def ready_for_answer(self):
        self.entry.focus_set()

    def close(self):
        self.root.destroy()

    # ---- the typing box ----
    def on_typed(self, *args):
        self.typing(bool(self.entry.get()))

    def on_send(self, event=None):
        text = self.entry.get()
        if text.strip() and not self.busy and self.active:
            self.entry.delete(0, "end")
            self.answer(text)

    # ---- main loop ----
    def tick(self):
        self.tick_once()
        self.root.after(100, self.tick)

    def run(self):
        self.start()
        self.root.after(100, self.tick)
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
