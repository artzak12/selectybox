"""Interfaz nativa (CustomTkinter) alineada con logo y paleta de marca."""

from __future__ import annotations

import math
import sys
import time

import customtkinter as ctk
from PIL import Image

from pathlib import Path

from selecybox.branding import build_palette, find_logo_path, load_logo_pil
from selecybox.slideshow import list_slideshow_images, load_slide_pil
from selecybox.state import BoxType, box_display_name, get_state, persist_state, price_for_box_type
from selecybox.tts import speak_announcement_async
from selecybox.video_tv import find_selectybox_video, letterbox_bgr, try_import_cv2
from selecybox.webhook_server import WebhookServer

_SLIDE_INTERVAL_MS = 7000
# Vídeo: ≤960p; el label escala al hueco (menos CPU).
_VIDEO_DISP_MAX_W = 960
_VIDEO_DISP_MAX_H = 540

# Panel de compra (TV): rojo vivo tipo logo.
_LIVE_RED = "#FF1528"
_PURCHASE_OVERLAY_BG = "#050506"
_PURCHASE_CARD_BG = "#0e0a0c"
_PURCHASE_MUTED = "#a8a8ae"
# Número confirmado en pantalla (alto contraste sobre negro).
_PICK_GREEN = "#4ade80"
_PICK_GREEN_BORDER = "#22c55e"
_PICK_GREEN_BG = "#0a1f14"

_POST_PICK_MS = 15_000


def _tv_ui_family() -> str:
    """Sans moderna según SO (Segoe UI en Windows)."""
    if sys.platform == "win32":
        return "Segoe UI"
    if sys.platform == "darwin":
        return "Helvetica Neue"
    return "DejaVu Sans"


def _tv_font(size: int, *, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=_tv_ui_family(), size=size, weight=weight)


def _panel_font(size: int, *, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=_tv_ui_family(), size=size, weight=weight)


def _tts_has_escogido_caja(label: str | None) -> str:
    """Evita repetir «caja» si la etiqueta ya lleva prefijo comercial."""
    if not label:
        return ""
    s = label.strip()
    low = s.lower()
    if low.startswith("caja "):
        rest = s[5:].strip()
        return f"Has escogido la caja {rest}."
    if low.startswith("box "):
        rest = s[4:].strip()
        return f"Has escogido la caja {rest}."
    return f"Has escogido la caja {s}."


class TVWindow(ctk.CTkToplevel):
    """Ventana TV: vídeo en bucle; al comprar, panel encima + voz; números abajo."""

    def __init__(self, master: ctk.CTk, palette: dict[str, str], logo_pil: Image.Image | None):
        super().__init__(master)
        self.palette = palette
        self._logo_pil = logo_pil
        self.title("SelecyBox — Pantalla LIVE")
        self.configure(fg_color=palette["bg"])
        self._fullscreen: bool = False

        self._slide_paths: list = []
        self._slide_index = 0
        self._slide_after_id: str | int | None = None
        self._slide_ctk_img: ctk.CTkImage | None = None
        self._tts_spoken_at: str | None = None
        self._resize_debounce_id: str | int | None = None
        self._purchase_logo_debounce_id: str | int | None = None
        self._last_slide_size: tuple[int, int] = (0, 0)

        self._cap = None
        self._video_path: Path | None = None
        self._video_after_id: str | int | None = None
        self._video_ctk_img: ctk.CTkImage | None = None
        self._cv2 = try_import_cv2()
        self._video_fps = 30.0
        self._immersive = False
        self._video_display_w = 1280
        self._video_display_h = 720
        self._idle_media_cfg_id: str | int | None = None
        self._post_pick_timer_id: str | int | None = None
        self._pick_timer_sig: tuple[str, int] | None = None

        self.geometry("1280x720")
        self.minsize(960, 540)
        try:
            self.state("zoomed")
        except Exception:
            pass

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._hero = ctk.CTkFrame(self, fg_color="transparent")
        self._hero.grid(row=0, column=0, sticky="nsew", padx=0, pady=0)
        self._hero.grid_rowconfigure(0, weight=1)
        self._hero.grid_columnconfigure(0, weight=1)

        self._idle_media = ctk.CTkFrame(self._hero, fg_color="#000000", corner_radius=16)
        self._idle_media.grid(row=0, column=0, sticky="nsew")
        self._idle_media.grid_rowconfigure(0, weight=1)
        self._idle_media.grid_columnconfigure(0, weight=1)

        self._video_label = ctk.CTkLabel(
            self._idle_media,
            text="",
            fg_color="#000000",
            font=ctk.CTkFont(size=16),
            text_color=palette["text_muted"],
        )
        self._video_label.grid(row=0, column=0, sticky="nsew")

        self._slide_holder = ctk.CTkFrame(
            self._idle_media,
            fg_color=palette["surface_elev"],
            corner_radius=16,
            border_width=2,
            border_color=palette["border"],
        )
        self._slide_holder.grid_rowconfigure(0, weight=1)
        self._slide_holder.grid_columnconfigure(0, weight=1)
        self._slide_image_lbl = ctk.CTkLabel(
            self._slide_holder,
            text="",
            font=ctk.CTkFont(size=18),
            text_color=palette["text_muted"],
            justify="center",
        )
        self._slide_image_lbl.grid(row=0, column=0, sticky="nsew", padx=16, pady=16)
        self._slide_holder.bind("<Configure>", self._on_slide_holder_configure)
        self._slide_holder.grid_remove()
        self._idle_media.bind("<Configure>", self._on_idle_media_configure)

        self._purchase_overlay = ctk.CTkFrame(
            self,
            fg_color=_PURCHASE_OVERLAY_BG,
            corner_radius=0,
            border_width=0,
        )
        self._purchase_center = ctk.CTkFrame(self._purchase_overlay, fg_color="transparent")
        self._purchase_logo_label = ctk.CTkLabel(self._purchase_center, text="", fg_color="transparent")
        self._purchase_logo_label.pack(pady=(40, 28))
        self._purchase_head = ctk.CTkLabel(
            self._purchase_center,
            text="",
            font=_tv_font(96, weight="bold"),
            text_color=_LIVE_RED,
            fg_color="transparent",
            justify="center",
        )
        self._purchase_head.pack()
        self._purchase_sub = ctk.CTkLabel(
            self._purchase_center,
            text="Elige un número en pantalla",
            font=_tv_font(40),
            text_color=_PURCHASE_MUTED,
            fg_color="transparent",
            justify="center",
        )
        self._purchase_sub.pack(pady=(18, 52))
        self._purchase_nums_host = ctk.CTkFrame(self._purchase_center, fg_color="transparent")
        self._purchase_nums_host.pack()
        self._purchase_empty_hint = ctk.CTkLabel(
            self._purchase_center,
            text="Configura la cantidad de cajas en el panel de control.",
            font=_tv_font(22),
            text_color="#6b6b70",
            fg_color="transparent",
            justify="center",
        )
        self._purchase_center.place(relx=0.5, rely=0.36, anchor="center")
        self._purchase_overlay.place_forget()
        self._purchase_ctk_logo: ctk.CTkImage | None = None

        self._nums_outer = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color=palette["surface_elev"],
            scrollbar_button_hover_color=palette["border"],
        )
        self._nums_outer.grid_remove()
        self._nums_inner = ctk.CTkFrame(self._nums_outer, fg_color="transparent")
        self._nums_inner.pack(fill="both", expand=True)

        self._hint = ctk.CTkLabel(
            self,
            text="Configura la cantidad de cajas en el panel de control.",
            font=ctk.CTkFont(size=16),
            text_color=palette["text_muted"],
        )
        self._hint.grid_remove()

        self.bind("<Escape>", lambda e: self._toggle_fullscreen())
        self.bind("<Configure>", self._on_tv_window_configure)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(400, self._sync_wraplength)
        self.refresh()

    def destroy(self) -> None:
        self._cancel_slide_timer()
        self._cancel_video_loop()
        self._release_capture()
        rid = self._resize_debounce_id
        if rid is not None:
            try:
                self.after_cancel(rid)
            except Exception:
                pass
            self._resize_debounce_id = None
        mid = self._idle_media_cfg_id
        if mid is not None:
            try:
                self.after_cancel(mid)
            except Exception:
                pass
            self._idle_media_cfg_id = None
        plid = self._purchase_logo_debounce_id
        if plid is not None:
            try:
                self.after_cancel(plid)
            except Exception:
                pass
            self._purchase_logo_debounce_id = None
        ptid = self._post_pick_timer_id
        if ptid is not None:
            try:
                self.after_cancel(ptid)
            except Exception:
                pass
            self._post_pick_timer_id = None
        super().destroy()

    def _on_close(self) -> None:
        self._cancel_slide_timer()
        self._cancel_video_loop()
        self.withdraw()

    def show_and_focus(self) -> None:
        self.deiconify()
        self.lift()
        self.focus_force()

    def _toggle_fullscreen(self) -> None:
        self.set_fullscreen(not self._fullscreen)

    def set_fullscreen(self, on: bool) -> None:
        on = bool(on)
        if on == self._fullscreen:
            return
        self._fullscreen = on
        self.attributes("-fullscreen", on)

    def _on_idle_media_configure(self, event) -> None:
        if event.widget is not self._idle_media:
            return
        w, h = event.width, event.height
        if w < 24 or h < 24:
            return
        if self._idle_media_cfg_id is not None:
            try:
                self.after_cancel(self._idle_media_cfg_id)
            except Exception:
                pass
        self._idle_media_cfg_id = self.after(60, self._commit_video_target_size)

    def _commit_video_target_size(self) -> None:
        self._idle_media_cfg_id = None
        try:
            self._video_display_w = max(32, self._idle_media.winfo_width() - 2)
            self._video_display_h = max(32, self._idle_media.winfo_height() - 2)
        except Exception:
            pass

    def _set_layout_immersive(self, on: bool) -> None:
        if on == self._immersive:
            return
        self._immersive = on
        self._hint.grid_remove()
        self._nums_outer.grid_remove()
        if on:
            self._hero.grid(row=0, column=0, sticky="nsew", padx=0, pady=0)
            self._idle_media.configure(corner_radius=0)
        else:
            self._hero.grid(row=0, column=0, sticky="nsew", padx=10, pady=(8, 10))
            self._idle_media.configure(corner_radius=16)

    def _rebuild_purchase_numbers(self, nums: list[int]) -> None:
        for w in self._purchase_nums_host.winfo_children():
            w.destroy()
        if not nums:
            return
        n = len(nums)
        cols = n if n <= 6 else max(5, min(12, int(n**0.5 + 4)))
        font_main = 118 if n <= 5 else 88 if n <= 12 else 68 if n <= 24 else 52
        pill_w, pill_h = (200, 200) if n <= 5 else (160, 160) if n <= 12 else (128, 128) if n <= 24 else (104, 104)
        row_fr: ctk.CTkFrame | None = None
        for i, num in enumerate(nums):
            if i % cols == 0:
                row_fr = ctk.CTkFrame(self._purchase_nums_host, fg_color="transparent")
                row_fr.pack(pady=18)
            pill = ctk.CTkFrame(
                row_fr,
                fg_color=_PURCHASE_CARD_BG,
                corner_radius=pill_h // 2,
                border_width=3,
                border_color=_LIVE_RED,
                width=pill_w,
                height=pill_h,
            )
            pill.pack(side="left", padx=18)
            pill.pack_propagate(False)
            ctk.CTkLabel(
                pill,
                text=str(num),
                font=_tv_font(font_main, weight="bold"),
                text_color=_LIVE_RED,
                fg_color="transparent",
            ).place(relx=0.5, rely=0.5, anchor="center")

    def _rebuild_purchase_chosen_green(self, num: int) -> None:
        for w in self._purchase_nums_host.winfo_children():
            w.destroy()
        row_fr = ctk.CTkFrame(self._purchase_nums_host, fg_color="transparent")
        row_fr.pack(pady=18)
        pill_w, pill_h = 260, 260
        pill = ctk.CTkFrame(
            row_fr,
            fg_color=_PICK_GREEN_BG,
            corner_radius=pill_h // 2,
            border_width=4,
            border_color=_PICK_GREEN_BORDER,
            width=pill_w,
            height=pill_h,
        )
        pill.pack()
        pill.pack_propagate(False)
        ctk.CTkLabel(
            pill,
            text=str(num),
            font=_tv_font(140, weight="bold"),
            text_color=_PICK_GREEN,
            fg_color="transparent",
        ).place(relx=0.5, rely=0.5, anchor="center")

    def _sync_pick_timer(self, new_sig: tuple[str, int] | None) -> None:
        if new_sig == self._pick_timer_sig:
            return
        if self._post_pick_timer_id is not None:
            try:
                self.after_cancel(self._post_pick_timer_id)
            except Exception:
                pass
            self._post_pick_timer_id = None
        self._pick_timer_sig = new_sig
        if new_sig is not None:
            self._post_pick_timer_id = self.after(_POST_PICK_MS, self._on_post_pick_timeout)

    def _on_post_pick_timeout(self) -> None:
        self._post_pick_timer_id = None
        self._pick_timer_sig = None
        get_state().clear_announcement()
        persist_state()
        try:
            m = self.master
            if m is not None and hasattr(m, "_refresh_aux_ui"):
                m._refresh_aux_ui()
        except Exception:
            pass
        self.refresh()

    def _sync_wraplength(self) -> None:
        try:
            w = max(400, self.winfo_width() - 80)
            self._purchase_head.configure(wraplength=w)
            self._purchase_sub.configure(wraplength=w)
        except Exception:
            pass
        self.after(500, self._sync_wraplength)

    def _on_tv_window_configure(self, event) -> None:
        if event.widget is not self:
            return
        st = get_state().snapshot()
        if not (st.get("current_customer_name") and st.get("current_box_label")):
            return
        if self._purchase_logo_debounce_id is not None:
            try:
                self.after_cancel(self._purchase_logo_debounce_id)
            except Exception:
                pass
        self._purchase_logo_debounce_id = self.after(120, self._debounced_purchase_logo)

    def _debounced_purchase_logo(self) -> None:
        self._purchase_logo_debounce_id = None
        st = get_state().snapshot()
        if not (st.get("current_customer_name") and st.get("current_box_label")):
            return
        self._apply_purchase_logo()

    def _apply_purchase_logo(self) -> None:
        try:
            win_w = max(640, self.winfo_width())
        except Exception:
            win_w = 1280
        target_w = max(320, min(720, int(win_w * 0.48)))
        if self._logo_pil is None:
            self._purchase_ctk_logo = None
            self._purchase_logo_label.configure(
                image=None,
                text="SELECTY BOX",
                font=_tv_font(56, weight="bold"),
                text_color="#f5f5f5",
            )
            return
        im = self._logo_pil.copy()
        if im.width <= 0:
            return
        # Solo reducir si hace falta; no ampliar más allá del PNG (evita pixelado).
        tw = min(target_w, im.width)
        ratio = tw / im.width
        nh = max(1, int(im.height * ratio))
        im = im.resize((tw, nh), Image.Resampling.LANCZOS)
        self._purchase_ctk_logo = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
        self._purchase_logo_label.configure(image=self._purchase_ctk_logo, text="")

    def _cancel_slide_timer(self) -> None:
        if self._slide_after_id is not None:
            try:
                self.after_cancel(self._slide_after_id)
            except Exception:
                pass
            self._slide_after_id = None

    def _schedule_slide_advance(self) -> None:
        self._cancel_slide_timer()
        if not self._slide_paths:
            return
        self._slide_after_id = self.after(_SLIDE_INTERVAL_MS, self._advance_slide)

    def _advance_slide(self) -> None:
        self._slide_after_id = None
        st = get_state().snapshot()
        if st.get("current_customer_name") and st.get("current_box_label"):
            return
        if not self._slide_paths:
            return
        self._slide_index = (self._slide_index + 1) % len(self._slide_paths)
        self._render_slide_image()
        self._schedule_slide_advance()

    def _on_slide_holder_configure(self, event) -> None:
        if event.widget is not self._slide_holder:
            return
        st = get_state().snapshot()
        if st.get("current_customer_name") and st.get("current_box_label"):
            return
        if not self._slide_paths:
            return
        w, h = event.width, event.height
        if w < 80 or h < 80:
            return
        if abs(w - self._last_slide_size[0]) < 24 and abs(h - self._last_slide_size[1]) < 24:
            return
        self._last_slide_size = (w, h)
        if self._resize_debounce_id is not None:
            try:
                self.after_cancel(self._resize_debounce_id)
            except Exception:
                pass
        self._resize_debounce_id = self.after(150, self._debounced_render_slide)

    def _debounced_render_slide(self) -> None:
        self._resize_debounce_id = None
        self._render_slide_image()

    def _render_slide_image(self) -> None:
        if not self._slide_paths:
            return
        self.update_idletasks()
        path = self._slide_paths[self._slide_index]
        iw = max(120, self._slide_holder.winfo_width() - 40)
        ih = max(120, self._slide_holder.winfo_height() - 40)
        pil = load_slide_pil(path, iw, ih)
        if pil is None:
            self._slide_image_lbl.configure(image=None, text="No se pudo cargar la imagen.", text_color=self.palette["danger"])
            return
        self._slide_ctk_img = ctk.CTkImage(light_image=pil, dark_image=pil, size=pil.size)
        self._slide_image_lbl.configure(image=self._slide_ctk_img, text="")

    def _cancel_video_loop(self) -> None:
        if self._video_after_id is not None:
            try:
                self.after_cancel(self._video_after_id)
            except Exception:
                pass
            self._video_after_id = None

    def _release_capture(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
        self._cap = None
        self._video_path = None

    def _open_capture(self, path: Path) -> bool:
        if self._cv2 is None:
            self._cv2 = try_import_cv2()
        if self._cv2 is None:
            return False
        if self._video_path == path and self._cap is not None and self._cap.isOpened():
            return True
        self._release_capture()
        self._cap = self._cv2.VideoCapture(str(path))
        self._video_path = path
        if self._cap and self._cap.isOpened():
            try:
                self._cap.set(self._cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            raw = float(self._cap.get(self._cv2.CAP_PROP_FPS) or 0.0)
            # Metadatos rotos: 0, 10, 15… en promos reales suelen ser ~25–30.
            if not math.isfinite(raw) or raw < 8.0:
                raw = 30.0
            elif 8.0 <= raw < 22.0:
                raw = 30.0
            elif raw > 72.0:
                raw = 60.0
            self._video_fps = raw
            return True
        return False

    def _start_video_loop(self) -> None:
        self._cancel_video_loop()
        vp = find_selectybox_video()
        if not vp or self._cv2 is None:
            return
        if not self._open_capture(vp):
            return
        self._video_after_id = self.after(1, self._video_tick)

    def _video_tick(self) -> None:
        self._video_after_id = None
        fallback_ms = 33
        t0 = time.perf_counter()
        try:
            # No usar snapshot(): reconstruye dict/listas cada frame y encarece el bucle.
            live = get_state()
            if live.current_customer_name and live.current_box_type:
                return
            if self._cap is None or not self._cap.isOpened() or self._cv2 is None:
                return
            fps = max(12.0, min(60.0, float(self._video_fps)))
            frame_ms = 1000.0 / fps

            tw = max(32, self._video_display_w)
            th = max(32, self._video_display_h)
            dw = min(tw, _VIDEO_DISP_MAX_W)
            dh = min(th, _VIDEO_DISP_MAX_H)

            lag = getattr(self, "_video_prev_tick_ms", 0.0)
            if lag > frame_ms * 1.1:
                self._cap.grab()
            if lag > frame_ms * 2.2:
                self._cap.grab()

            ok, frame = self._cap.read()
            if not ok:
                self._cap.set(self._cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = self._cap.read()
            if not ok:
                self._video_after_id = self.after(400, self._video_tick)
                return

            boxed = letterbox_bgr(frame, dw, dh, self._cv2)
            if boxed is None:
                delay_ms = max(16, int(1000.0 / fps))
                self._video_after_id = self.after(delay_ms, self._video_tick)
                return
            rgb = self._cv2.cvtColor(boxed, self._cv2.COLOR_BGR2RGB)
            pil = Image.fromarray(rgb)
            # Un solo tamaño: letterbox ya fijó dw×dh. Evita reescalar otra vez (antes se ampliaba a 1600×900).
            self._video_ctk_img = ctk.CTkImage(light_image=pil, dark_image=pil, size=pil.size)
            self._video_label.configure(image=self._video_ctk_img, text="")

            used_ms = (time.perf_counter() - t0) * 1000.0
            self._video_prev_tick_ms = used_ms
            delay_ms = max(1, int(round(frame_ms - used_ms)))
            self._video_after_id = self.after(delay_ms, self._video_tick)
        except Exception:
            self._video_after_id = self.after(fallback_ms, self._video_tick)

    def _fill_slideshow_or_placeholder(self) -> None:
        self._slide_paths = list_slideshow_images()
        if self._slide_index >= len(self._slide_paths):
            self._slide_index = 0
        if self._slide_paths:
            self._slide_image_lbl.configure(text_color=self.palette["text_muted"], font=ctk.CTkFont(size=14))
            self._last_slide_size = (0, 0)
            self._render_slide_image()
            self._schedule_slide_advance()
        else:
            self._cancel_slide_timer()
            self._slide_ctk_img = None
            self._slide_image_lbl.configure(
                image=None,
                text=(
                    "Añade «Selectybox.mp4» en la carpeta del proyecto\n"
                    "o imágenes en «slideshow»."
                ),
                text_color=self.palette["text_muted"],
                font=ctk.CTkFont(size=18),
            )

    def _apply_hero_layout(self, has_ann: bool) -> None:
        if has_ann:
            self._set_layout_immersive(False)
            self._cancel_slide_timer()
            self._cancel_video_loop()
            self._purchase_overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._purchase_overlay.lift()
            return

        self._purchase_overlay.place_forget()
        vid_path = find_selectybox_video()
        if vid_path and self._cv2 and self._open_capture(vid_path):
            self._set_layout_immersive(True)
            self._video_label.grid(row=0, column=0, sticky="nsew")
            self._slide_holder.grid_remove()
            self._cancel_slide_timer()
            self.after(80, self._commit_video_target_size)
            if self._video_after_id is None:
                self._start_video_loop()
            return

        self._set_layout_immersive(False)
        self._cancel_video_loop()
        self._release_capture()
        self._video_label.grid_remove()
        self._slide_holder.grid(row=0, column=0, sticky="nsew")
        self._fill_slideshow_or_placeholder()

    def refresh(self) -> None:
        st = get_state().snapshot()
        purchases = get_state().purchases
        purchases_snap: list = st.get("purchases") or []
        name = st.get("current_customer_name")
        label = st.get("current_box_label")
        nums: list[int] = st.get("available_numbers") or []

        has_ann = bool(name and label)
        chosen_num: int | None = None
        pick_sig: tuple[str, int] | None = None
        if has_ann and name and purchases_snap:
            last_d = purchases_snap[-1]
            if last_d.get("name") == name and last_d.get("number_chosen") is not None:
                chosen_num = int(last_d["number_chosen"])
                pick_sig = (str(last_d.get("at") or ""), chosen_num)

        tts_a = f"Felicidades {name} elige un número en pantalla."
        tts_b = _tts_has_escogido_caja(label)

        self._apply_hero_layout(has_ann)
        self._sync_pick_timer(pick_sig if has_ann else None)

        if has_ann:
            self._purchase_head.configure(text=f"¡ Felicidades {name} !")
            if chosen_num is not None:
                self._purchase_sub.configure(text="¡Número elegido!", font=_tv_font(44, weight="bold"))
            else:
                self._purchase_sub.configure(text="Elige un número en pantalla", font=_tv_font(40))
            self._apply_purchase_logo()
            if purchases and purchases[-1].name == (name or ""):
                key = purchases[-1].at
                if key != self._tts_spoken_at:
                    self._tts_spoken_at = key
                    speak_announcement_async(tts_a, tts_b)
        else:
            self._purchase_head.configure(text="")
            for w in self._purchase_nums_host.winfo_children():
                w.destroy()
            self._purchase_empty_hint.pack_forget()

        for w in self._nums_inner.winfo_children():
            w.destroy()

        if not has_ann:
            self._nums_outer.grid_remove()
            self._hint.grid_remove()
            return

        self._nums_outer.grid_remove()
        self._hint.grid_remove()

        if chosen_num is not None:
            self._purchase_empty_hint.pack_forget()
            self._rebuild_purchase_chosen_green(chosen_num)
        elif not nums:
            for w in self._purchase_nums_host.winfo_children():
                w.destroy()
            self._purchase_empty_hint.pack(pady=16)
        else:
            self._purchase_empty_hint.pack_forget()
            self._rebuild_purchase_numbers(nums)


class ControlApp(ctk.CTk):
    """Panel de operador."""

    def __init__(self, logo_path, palette: dict[str, str], logo_pil: Image.Image | None):
        super().__init__()
        self.logo_path = logo_path
        self.palette = palette
        self._logo_pil = logo_pil
        self._tv: TVWindow | None = None

        self.title("SelecyBox — Control")
        self.configure(fg_color=palette["bg"])
        self.geometry("1100x780")
        self.minsize(900, 640)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)

        header = ctk.CTkFrame(self, fg_color=palette["surface"], corner_radius=0, height=100)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(2, weight=1)

        if logo_pil is not None:
            sm = logo_pil.copy()
            mh = 72
            if sm.height > mh:
                nw = max(1, int(sm.width * mh / sm.height))
                sm = sm.resize((nw, mh), Image.Resampling.LANCZOS)
            self._hdr_logo_img = ctk.CTkImage(light_image=sm, dark_image=sm, size=sm.size)
            ctk.CTkLabel(header, image=self._hdr_logo_img, text="").grid(row=0, column=0, padx=(24, 16), pady=16)

        tit = ctk.CTkFrame(header, fg_color="transparent")
        tit.grid(row=0, column=1, sticky="w", pady=16)
        ctk.CTkLabel(
            tit,
            text="SelecyBox",
            font=_panel_font(24, weight="bold"),
            text_color=palette["text"],
        ).pack(anchor="w")
        ctk.CTkLabel(
            tit,
            text="Panel de control",
            font=_panel_font(13),
            text_color=palette["text_muted"],
        ).pack(anchor="w")

        hdr_btns = ctk.CTkFrame(header, fg_color="transparent")
        hdr_btns.grid(row=0, column=2, sticky="e", padx=24, pady=16)
        ctk.CTkButton(
            hdr_btns,
            text="Abrir TV",
            width=130,
            height=38,
            corner_radius=12,
            fg_color=palette["accent"],
            hover_color=palette["accent2"],
            text_color="#0a0a0c",
            font=_panel_font(14, weight="bold"),
            command=self._open_tv,
        ).pack(side="left", padx=(0, 10))
        self._var_fs = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            hdr_btns,
            text="TV a pantalla completa",
            variable=self._var_fs,
            command=self._on_fs_toggle,
            text_color=palette["text_muted"],
            fg_color=palette["accent"],
            hover_color=palette["accent2"],
        ).pack(side="left")

        p = palette
        tabs = ctk.CTkTabview(
            self,
            fg_color=p["bg"],
            segmented_button_fg_color=p["surface"],
            segmented_button_selected_color=p["accent"],
            segmented_button_selected_hover_color=p["accent2"],
            segmented_button_unselected_color=p["surface_elev"],
            segmented_button_unselected_hover_color=p["border"],
            text_color=p["text"],
            corner_radius=14,
            border_width=1,
            border_color=p["border"],
            anchor="nw",
        )
        tabs.grid(row=1, column=0, sticky="nsew", padx=20, pady=(12, 6))
        try:
            tabs._segmented_button.configure(font=_panel_font(13, weight="bold"))
        except Exception:
            pass

        tab_stock = tabs.add("Stock cajas")
        tab_num = tabs.add("Nº caja")
        tab_stats = tabs.add("Estadísticas")
        tab_web = tabs.add("Shopify")

        def _scroll(parent):
            return ctk.CTkScrollableFrame(
                parent,
                fg_color="transparent",
                scrollbar_button_color=p["surface_elev"],
                scrollbar_button_hover_color=p["border"],
            )

        # —— Pestaña 1: Stock ——
        sf1 = _scroll(tab_stock)
        sf1.pack(fill="both", expand=True, padx=2, pady=4)
        card1 = ctk.CTkFrame(sf1, fg_color=p["surface"], corner_radius=14, border_width=1, border_color=p["border"])
        card1.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            card1,
            text="Inventario",
            font=_panel_font(17, weight="bold"),
            text_color=p["accent"],
        ).pack(anchor="w", padx=18, pady=(16, 6))
        ctk.CTkLabel(
            card1,
            text="Las unidades definen cuántos números (1…N) verá el cliente en la TV al mostrar esa caja. "
            "Al registrar el número elegido se descuenta 1 y se actualiza facturación.",
            text_color=p["text_muted"],
            font=_panel_font(13),
            wraplength=920,
            justify="left",
        ).pack(anchor="w", padx=18, pady=(0, 14))
        r_stock = ctk.CTkFrame(card1, fg_color="transparent")
        r_stock.pack(fill="x", padx=18, pady=(0, 16))
        self._stock_entries: dict[str, ctk.CTkEntry] = {}
        for bt in BoxType:
            row_f = ctk.CTkFrame(r_stock, fg_color="transparent")
            row_f.pack(fill="x", pady=5)
            ctk.CTkLabel(
                row_f,
                text=f"{bt.display_name}",
                width=280,
                anchor="w",
                font=_panel_font(14),
                text_color=p["text"],
            ).pack(side="left")
            ctk.CTkLabel(
                row_f,
                text=f"{bt.price_eur} €",
                width=56,
                anchor="e",
                font=_panel_font(13),
                text_color=p["text_muted"],
            ).pack(side="left", padx=(0, 12))
            ent = ctk.CTkEntry(row_f, width=88, height=36, corner_radius=10, placeholder_text="0")
            ent.pack(side="left")
            self._stock_entries[bt.value] = ent
        ctk.CTkButton(
            r_stock,
            text="Guardar stock",
            width=160,
            height=38,
            corner_radius=12,
            fg_color=p["accent"],
            hover_color=p["accent2"],
            text_color="#0a0a0c",
            font=_panel_font(14, weight="bold"),
            command=self._save_stock,
        ).pack(anchor="w", pady=(14, 0))

        # —— Pestaña 2: Nº caja ——
        sf2 = _scroll(tab_num)
        sf2.pack(fill="both", expand=True, padx=2, pady=4)
        card_tv = ctk.CTkFrame(sf2, fg_color=p["surface"], corner_radius=14, border_width=1, border_color=p["border"])
        card_tv.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            card_tv,
            text="Poner en pantalla",
            font=_panel_font(17, weight="bold"),
            text_color=p["accent"],
        ).pack(anchor="w", padx=18, pady=(16, 10))
        r2 = ctk.CTkFrame(card_tv, fg_color="transparent")
        r2.pack(fill="x", padx=18, pady=(0, 16))
        ctk.CTkLabel(r2, text="Cliente", text_color=p["text_muted"], font=_panel_font(13)).pack(anchor="w")
        self._entry_name = ctk.CTkEntry(r2, height=36, corner_radius=10, placeholder_text="Nombre")
        self._entry_name.pack(fill="x", pady=(4, 12))
        ctk.CTkLabel(r2, text="Caja que elige", text_color=p["text_muted"], font=_panel_font(13)).pack(anchor="w")
        opts = [bt.display_name for bt in BoxType]
        vals = [bt.value for bt in BoxType]
        self._box_map = dict(zip(opts, vals))
        self._combo_var = ctk.StringVar(value=opts[0])
        self._combo_box = ctk.CTkComboBox(
            r2,
            values=opts,
            variable=self._combo_var,
            width=420,
            height=36,
            corner_radius=10,
            fg_color=p["surface_elev"],
            button_color=p["border"],
            font=_panel_font(14),
        )
        self._combo_box.set(opts[0])
        self._combo_box.pack(anchor="w", pady=(4, 14))
        ctk.CTkButton(
            r2,
            text="Mostrar en la TV",
            width=200,
            height=40,
            corner_radius=12,
            fg_color=p["accent"],
            hover_color=p["accent2"],
            text_color="#0a0a0c",
            font=_panel_font(15, weight="bold"),
            command=self._do_purchase,
        ).pack(anchor="w")

        card_pick = ctk.CTkFrame(sf2, fg_color=p["surface"], corner_radius=14, border_width=1, border_color=p["border"])
        card_pick.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            card_pick,
            text="Número elegido por el cliente",
            font=_panel_font(17, weight="bold"),
            text_color=p["accent"],
        ).pack(anchor="w", padx=18, pady=(16, 6))
        ctk.CTkLabel(
            card_pick,
            text="Escribe el número en el mensaje (p. ej. «el 7») y procesa para marcarlo en verde en la TV.",
            text_color=p["text_muted"],
            font=_panel_font(13),
            wraplength=920,
            justify="left",
        ).pack(anchor="w", padx=18, pady=(0, 12))
        r3 = ctk.CTkFrame(card_pick, fg_color="transparent")
        r3.pack(fill="x", padx=18, pady=(0, 14))
        ctk.CTkLabel(r3, text="Usuario (opcional)", text_color=p["text_muted"], font=_panel_font(13)).pack(anchor="w")
        self._entry_chatter = ctk.CTkEntry(r3, height=34, corner_radius=10, placeholder_text="@cliente")
        self._entry_chatter.pack(fill="x", pady=(4, 10))
        ctk.CTkLabel(r3, text="Mensaje", text_color=p["text_muted"], font=_panel_font(13)).pack(anchor="w")
        self._entry_chat = ctk.CTkEntry(r3, height=34, corner_radius=10, placeholder_text="Me quedo con el 12")
        self._entry_chat.pack(fill="x", pady=(4, 12))
        ctk.CTkButton(
            r3,
            text="Registrar número",
            width=180,
            height=38,
            corner_radius=12,
            fg_color=p["surface_elev"],
            hover_color=p["border"],
            font=_panel_font(14, weight="bold"),
            command=self._do_chat,
        ).pack(anchor="w")

        act = ctk.CTkFrame(sf2, fg_color="transparent")
        act.pack(fill="x", pady=(4, 8))
        ctk.CTkButton(
            act,
            text="Quitar felicitación en TV",
            height=34,
            corner_radius=10,
            fg_color=p["surface_elev"],
            hover_color=p["border"],
            font=_panel_font(13),
            command=self._clear_ann,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            act,
            text="Regenerar números (según stock caja actual)",
            height=34,
            corner_radius=10,
            fg_color=p["surface_elev"],
            hover_color=p["border"],
            font=_panel_font(13),
            command=self._reset_nums,
        ).pack(side="left")

        # —— Pestaña 3: Estadísticas ——
        sf3 = _scroll(tab_stats)
        sf3.pack(fill="both", expand=True, padx=2, pady=4)
        card_st = ctk.CTkFrame(sf3, fg_color=p["surface"], corner_radius=14, border_width=1, border_color=p["border"])
        card_st.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            card_st,
            text="Resumen",
            font=_panel_font(17, weight="bold"),
            text_color=p["accent"],
        ).pack(anchor="w", padx=18, pady=(16, 10))
        self._stats_frame = ctk.CTkFrame(card_st, fg_color="transparent")
        self._stats_frame.pack(fill="x", padx=18, pady=(0, 16))
        ctk.CTkLabel(
            sf3,
            text="Últimas compras",
            font=_panel_font(15, weight="bold"),
            text_color=p["accent"],
        ).pack(anchor="w", pady=(4, 6))
        self._txt_purchases = ctk.CTkTextbox(
            sf3, height=100, corner_radius=10, fg_color=p["surface_elev"], text_color=p["text"], font=_panel_font(13)
        )
        self._txt_purchases.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            sf3,
            text="Registro",
            font=_panel_font(15, weight="bold"),
            text_color=p["accent"],
        ).pack(anchor="w", pady=(4, 6))
        self._txt_log = ctk.CTkTextbox(
            sf3, height=120, corner_radius=10, fg_color=p["surface_elev"], text_color=p["text_muted"], font=_panel_font(12)
        )
        self._txt_log.pack(fill="both", expand=True, pady=(0, 8))

        # —— Pestaña: Webhook / tienda ——
        sf4 = _scroll(tab_web)
        sf4.pack(fill="both", expand=True, padx=2, pady=4)
        card_w = ctk.CTkFrame(sf4, fg_color=p["surface"], corner_radius=14, border_width=1, border_color=p["border"])
        card_w.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            card_w,
            text="Shopify → SelecyBox (webhook)",
            font=_panel_font(17, weight="bold"),
            text_color=p["accent"],
        ).pack(anchor="w", padx=18, pady=(16, 8))
        self._lbl_webhook_state = ctk.CTkLabel(
            card_w,
            text="Iniciando servicio…",
            font=_panel_font(14),
            text_color=p["text_muted"],
            wraplength=960,
            justify="left",
        )
        self._lbl_webhook_state.pack(anchor="w", padx=18, pady=(0, 12))
        self._txt_webhook_help = ctk.CTkTextbox(
            card_w,
            height=280,
            corner_radius=10,
            fg_color=p["surface_elev"],
            text_color=p["text"],
            font=_panel_font(13),
            wrap="word",
        )
        self._txt_webhook_help.pack(fill="x", padx=18, pady=(0, 16))
        help_txt = (
            "CONFIGURAR SHOPIFY\n\n"
            "1) Abre data/webhook.json en la carpeta del proyecto.\n"
            "   • shopify_webhook_secret: al crear el webhook, Shopify muestra un «signing secret» "
            "único; cópialo aquí (no uses la API secret de una app privada; es el del webhook).\n"
            "   • product_map: por cada producto LIVE, añade una línea. La clave puede ser:\n"
            "     – ID de producto (número de la URL del admin …/products/123456789)\n"
            "     – ID de variante (…/variants/987654321 en la URL o en el detalle de variante)\n"
            "     – SKU exacto del artículo\n"
            "     El valor debe ser uno de: textil_l, textil_xl, no_textil_l, new_l, zara_vintage_xl\n"
            "   • port: puerto local (ej. 8765). Reenvía ese puerto en el router o usa un túnel.\n\n"
            "2) URL pública hacia tu PC\n"
            "   Shopify no puede llamar a localhost. Usa ngrok, Cloudflare Tunnel u otra URL HTTPS "
            "que apunte a tu equipo en el puerto configurado.\n"
            "   URL del webhook (ejemplo): https://tu-tunel.ngrok-free.app/webhook/shopify\n\n"
            "3) Crear el webhook en Shopify\n"
            "   Admin → Configuración → Notificaciones → Webhooks → Crear webhook.\n"
            "   • Evento recomendado: «Pedido pagado» (orders/paid) para no disparar antes del pago.\n"
            "   • Formato: JSON.\n"
            "   • Pega la URL anterior y guarda; copia el signing secret a webhook.json.\n\n"
            "4) Comportamiento\n"
            "   Cada pedido: SelecyBox busca en line_items un producto/variante/SKU del mapa; "
            "el primero que coincida define la caja en TV. El nombre sale del cliente, envío o email.\n"
            "   Si reintentan el mismo pedido, se ignora el duplicado.\n\n"
            "5) Otros usos\n"
            "   POST genérico /webhook con Bearer shared_secret (ver webhook.json) para pruebas o integraciones.\n"
            "   Salud: GET http://127.0.0.1:PUERTO/health\n"
        )
        self._txt_webhook_help.insert("1.0", help_txt)
        self._txt_webhook_help.configure(state="disabled")

        self._status = ctk.CTkLabel(
            self,
            text="",
            font=_panel_font(13),
            text_color=p["text_muted"],
            anchor="w",
        )
        self._status.grid(row=2, column=0, sticky="ew", padx=24, pady=(0, 14))

        self._refresh_aux_ui()

        self._webhook = WebhookServer()
        wh_ok, wh_err, wh_port = self._webhook.start(self._webhook_bg_notify)
        if wh_ok and wh_port:
            base = f"http://127.0.0.1:{wh_port}"
            self._lbl_webhook_state.configure(
                text=(
                    f"Servidor listo. Pon esta URL en Shopify (con túnel HTTPS):\n"
                    f"{base}/webhook/shopify\n"
                    f"También: {base}/health  ·  POST genérico {base}/webhook"
                ),
                text_color=p["success"],
            )
            self._txt_webhook_help.configure(state="normal")
            self._txt_webhook_help.delete("1.0", "end")
            self._txt_webhook_help.insert(
                "1.0",
                help_txt.replace("PUERTO", str(wh_port)).replace("TU_SECRETO", "(tu shared_secret del json)"),
            )
            self._txt_webhook_help.configure(state="disabled")
        else:
            self._lbl_webhook_state.configure(
                text=f"No se inició el webhook: {wh_err or 'desactivado'}",
                text_color=p["danger"] if wh_err else p["text_muted"],
            )

        self.protocol("WM_DELETE_WINDOW", self._on_quit)

    def _on_quit(self) -> None:
        self._webhook.stop()
        persist_state()
        if self._tv is not None:
            try:
                self._tv.destroy()
            except Exception:
                pass
        self.destroy()

    def _open_tv(self) -> None:
        if self._tv is None or not self._tv.winfo_exists():
            self._tv = TVWindow(self, self.palette, self._logo_pil)
        self._tv.set_fullscreen(self._var_fs.get())
        self._tv.show_and_focus()
        self._tv.refresh()

    def _on_fs_toggle(self) -> None:
        if self._tv is not None and self._tv.winfo_exists():
            self._tv.set_fullscreen(self._var_fs.get())

    def _sync_tv(self) -> None:
        if self._tv is not None and self._tv.winfo_exists():
            self._tv.refresh()

    def _set_status(self, text: str, *, ok: bool | None = None) -> None:
        if ok is True:
            c = self.palette["success"]
        elif ok is False:
            c = self.palette["danger"]
        else:
            c = self.palette["text_muted"]
        self._status.configure(text=text, text_color=c)

    def _webhook_bg_notify(self, success: bool, message: str) -> None:
        def apply() -> None:
            self._apply_webhook_result(success, message)

        try:
            self.after(0, apply)
        except Exception:
            pass

    def _apply_webhook_result(self, success: bool, message: str) -> None:
        if success:
            self._refresh_aux_ui()
            self._sync_tv()
            self._set_status(message, ok=True)
        else:
            self._set_status(message, ok=False)

    def _do_purchase(self) -> None:
        name = self._entry_name.get().strip()
        if not name:
            self._set_status("Escribe el nombre del cliente.", ok=False)
            return
        label = self._combo_box.get()
        bt_val = self._box_map.get(label)
        if not bt_val:
            return
        try:
            bt = BoxType(bt_val)
        except ValueError:
            return
        ok, err = get_state().announce_purchase(name, bt)
        if not ok:
            self._set_status(err, ok=False)
            return
        persist_state()
        self._refresh_aux_ui()
        self._sync_tv()
        self._set_status("TV actualizada: números 1…N según stock de esa caja.", ok=True)

    def _do_chat(self) -> None:
        msg = self._entry_chat.get().strip()
        chatter = self._entry_chatter.get().strip() or "Cliente"
        if not msg:
            return
        ok, out = get_state().try_claim_number_from_chat(msg, chatter)
        persist_state()
        self._refresh_aux_ui()
        self._sync_tv()
        self._entry_chat.delete(0, "end")
        self._set_status(out, ok=ok)

    def _clear_ann(self) -> None:
        get_state().clear_announcement()
        persist_state()
        self._refresh_aux_ui()
        self._sync_tv()

    def _reset_nums(self) -> None:
        get_state().rebuild_numbers()
        persist_state()
        self._refresh_aux_ui()
        self._sync_tv()

    def _save_stock(self) -> None:
        st = get_state()
        for bt in BoxType:
            ent = self._stock_entries.get(bt.value)
            if not ent:
                continue
            raw = ent.get().strip()
            try:
                n = int(raw or "0")
            except ValueError:
                self._set_status(f"Unidades no válidas en {bt.display_name}.", ok=False)
                return
            if n < 0 or n > 99_999:
                self._set_status("Usa un entero entre 0 y 99999.", ok=False)
                return
            st.box_stock[bt.value] = n
        st._ensure_box_stock_keys()
        persist_state()
        self._refresh_aux_ui()
        self._set_status("Stock guardado.", ok=True)

    def _sync_stock_entries_from_state(self) -> None:
        st = get_state()
        for bt in BoxType:
            ent = self._stock_entries.get(bt.value)
            if not ent:
                continue
            val = str(st.stock_for(bt.value))
            if ent.get().strip() != val:
                ent.delete(0, "end")
                ent.insert(0, val)

    def _refresh_aux_ui(self) -> None:
        st = get_state().snapshot()
        pal = self.palette
        self._sync_stock_entries_from_state()

        for w in self._stats_frame.winfo_children():
            w.destroy()

        sold = st.get("sold_by_box") or st.get("stats_by_box") or {}
        rev = st.get("revenue_by_box_eur") or {}
        stock = st.get("box_stock") or {}
        total = float(st.get("total_revenue_eur") or 0)

        head = ctk.CTkFrame(self._stats_frame, fg_color="transparent")
        head.pack(fill="x", pady=(0, 6))
        for lab, w in [("Caja", 300), ("Vendidas", 72), ("Facturado", 100), ("Stock", 56)]:
            ctk.CTkLabel(
                head,
                text=lab,
                font=_panel_font(12, weight="bold"),
                text_color=pal["text_muted"],
                width=w,
                anchor="w",
            ).pack(side="left", padx=(0, 8))

        for bt in BoxType:
            row = ctk.CTkFrame(self._stats_frame, fg_color=pal["surface_elev"], corner_radius=8)
            row.pack(fill="x", pady=3)
            ctk.CTkLabel(
                row,
                text=f"{bt.display_name} ({bt.price_eur} €)",
                width=300,
                anchor="w",
                text_color=pal["text"],
                font=_panel_font(13),
            ).pack(side="left", padx=10, pady=8)
            ctk.CTkLabel(
                row,
                text=str(sold.get(bt.value, 0)),
                width=72,
                anchor="center",
                font=_panel_font(16, weight="bold"),
                text_color=pal["accent"],
            ).pack(side="left", padx=4, pady=8)
            ctk.CTkLabel(
                row,
                text=f"{rev.get(bt.value, 0):.0f} €",
                width=100,
                anchor="e",
                font=_panel_font(14),
                text_color=pal["success"],
            ).pack(side="left", padx=4, pady=8)
            ctk.CTkLabel(
                row,
                text=str(stock.get(bt.value, 0)),
                width=56,
                anchor="center",
                font=_panel_font(14),
                text_color=pal["text_muted"],
            ).pack(side="left", padx=4, pady=8)

        leg = float(rev.get("_legacy", 0) or 0)
        leg_n = int(st.get("legacy_completed_sales") or 0)
        if leg > 0 or leg_n > 0:
            leg_fr = ctk.CTkFrame(self._stats_frame, fg_color=pal["surface_elev"], corner_radius=8)
            leg_fr.pack(fill="x", pady=3)
            ctk.CTkLabel(
                leg_fr,
                text="Otras cajas (sesión antigua)",
                width=300,
                anchor="w",
                text_color=pal["text_muted"],
            ).pack(side="left", padx=10, pady=8)
            ctk.CTkLabel(
                leg_fr,
                text=str(leg_n) if leg_n else "—",
                width=72,
                anchor="center",
                font=_panel_font(16, weight="bold"),
                text_color=pal["accent"],
            ).pack(side="left", padx=4, pady=8)
            ctk.CTkLabel(
                leg_fr,
                text=f"{leg:.0f} €",
                width=100,
                anchor="e",
                text_color=pal["success"],
            ).pack(side="left", padx=4, pady=8)

        ctk.CTkLabel(
            self._stats_frame,
            text=f"Total facturado (número asignado): {total:.0f} €",
            font=_panel_font(16, weight="bold"),
            text_color=pal["accent"],
        ).pack(anchor="w", pady=(12, 4))

        purchases = st.get("purchases") or []
        lines = []
        for p in reversed(purchases[-20:]):
            num = f" · Nº {p['number_chosen']}" if p.get("number_chosen") is not None else ""
            bname = box_display_name(p.get("box_type", ""))
            extra = ""
            if p.get("number_chosen") is not None:
                extra = f" · {price_for_box_type(p['box_type'])} €"
            lines.append(f"• {p['name']} — {bname}{num}{extra}")
        self._txt_purchases.configure(state="normal")
        self._txt_purchases.delete("1.0", "end")
        self._txt_purchases.insert("1.0", "\n".join(lines) if lines else "Sin compras aún.")
        self._txt_purchases.configure(state="disabled")

        log = st.get("chat_log_tail") or []
        self._txt_log.configure(state="normal")
        self._txt_log.delete("1.0", "end")
        for item in reversed(log):
            self._txt_log.insert("end", f"{item.get('at','')}  {item.get('text','')}\n")
        self._txt_log.configure(state="disabled")


def main() -> None:
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")

    logo_path = find_logo_path()
    palette = build_palette(logo_path)
    # Alta resolución para la TV; el panel de control reescala el header desde la misma imagen.
    logo_pil = load_logo_pil(logo_path, max_height=None)

    app = ControlApp(logo_path, palette, logo_pil)
    app.mainloop()
