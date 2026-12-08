import bpy

# ============================================================
# CONFIGURATION
# ============================================================
ATLAS_W = 320
N_DIGITS = 10
SCREEN_NAME = "SSD1306_screen"
DIGIT_NAMES = ["SSD1306_digit_1", "SSD1306_digit_2", "SSD1306_digit_3",]

# ============================================================
# GESTION D'UN DIGIT
# ============================================================
def set_digit(obj_name, digit, rot=1, swap=False, flip_u=False, flip_v=False):
    obj = bpy.data.objects[obj_name]
    me = obj.data
    uv = me.uv_layers.active.data
    digit = int(digit)
    eps = 0.5 / ATLAS_W
    u0 = digit / N_DIGITS + eps
    u1 = (digit + 1) / N_DIGITS - eps
    co = [v.co for v in me.vertices]
    mins = [min(c[i] for c in co) for i in range(3)]
    maxs = [max(c[i] for c in co) for i in range(3)]
    ext = [maxs[i] - mins[i] for i in range(3)]
    a, b = sorted(range(3), key=lambda i: ext[i], reverse=True)[:2]
    a, b = sorted((a, b))
    if swap:
        a, b = b, a
    for loop in me.loops:
        c = me.vertices[loop.vertex_index].co
        s = (c[a] - mins[a]) / ext[a]
        t = (c[b] - mins[b]) / ext[b]
        if flip_u:
            s = 1 - s
        if flip_v:
            t = 1 - t
        # Rotation de 90° anti-horaire
        for i in range(rot % 4):
            s, t = t, 1 - s
        uv[loop.index].uv = (u0 + s * (u1 - u0), t)

# ============================================================
# AFFICHAGE DU BPM
# ============================================================
def set_bpm(bpm):
    bpm = max(0, min(999, int(bpm)))
    hundreds = bpm // 100
    tens = (bpm // 10) % 10
    units = bpm % 10
    digit_1 = bpy.data.objects["SSD1306_digit_1"]
    digit_2 = bpy.data.objects["SSD1306_digit_2"]
    digit_3 = bpy.data.objects["SSD1306_digit_3"]
    # 100 -> 999
    if bpm >= 100:
        digit_1.hide_viewport = False
        digit_1.hide_render = False
        digit_2.hide_viewport = False
        digit_2.hide_render = False
        digit_3.hide_viewport = False
        digit_3.hide_render = False
        set_digit("SSD1306_digit_1", hundreds)
        set_digit("SSD1306_digit_2", tens)
        set_digit("SSD1306_digit_3", units)
    # 10 -> 99
    elif bpm >= 10:
        digit_1.hide_viewport = True
        digit_1.hide_render = True
        digit_2.hide_viewport = False
        digit_2.hide_render = False
        digit_3.hide_viewport = False
        digit_3.hide_render = False
        set_digit("SSD1306_digit_2", tens)
        set_digit("SSD1306_digit_3", units)
    # 0 -> 9
    else:
        digit_1.hide_viewport = True
        digit_1.hide_render = True
        digit_2.hide_viewport = True
        digit_2.hide_render = True
        digit_3.hide_viewport = False
        digit_3.hide_render = False
        set_digit("SSD1306_digit_3", units)

# ============================================================
# MISE À JOUR DEPUIS LA PROPRIÉTÉ BPM
# ===========================================================
def update_bpm():
    screen = bpy.data.objects.get(SCREEN_NAME)
    if screen is None:
        print("ERREUR : SSD1306_screen introuvable")
        return
    bpm = screen.get("BPM", 72)
    set_bpm(bpm)
    print(f"MedAId : {int(bpm)} BPM")

# Mise à jour immédiate
update_bpm()

# ============================================================
# MISE À JOUR AUTOMATIQUE À CHAQUE FRAME
# ============================================================
def update_bpm_on_frame(scene):
    update_bpm()

# Évite d'empiler plusieurs handlers
bpy.app.handlers.frame_change_pre[:] = [h for h in bpy.app.handlers.frame_change_pre if getattr(h, "__name__", "") != "update_bpm_on_frame"]
bpy.app.handlers.frame_change_pre.append(update_bpm_on_frame)

def set_indicator(state, rot=1, swap=False, flip_u=False, flip_v=False):
    obj = bpy.data.objects["SSD1306_BPM_blinker"]
    me = obj.data
    uv = me.uv_layers.active.data
    state = int(state)
    ATLAS_W = 400
    N_STATES = 2
    eps = 0.5 / ATLAS_W
    u0 = state / N_STATES + eps
    u1 = (state + 1) / N_STATES - eps
    co = [v.co for v in me.vertices]
    mins = [min(c[i] for c in co) for i in range(3)]
    maxs = [max(c[i] for c in co) for i in range(3)]
    ext = [maxs[i] - mins[i] for i in range(3)]
    a, b = sorted(range(3), key=lambda i: ext[i], reverse=True)[:2]
    a, b = sorted((a, b))
    if swap:
        a, b = b, a
    for loop in me.loops:
        c = me.vertices[loop.vertex_index].co
        s = (c[a] - mins[a]) / ext[a]
        t = (c[b] - mins[b]) / ext[b]
        if flip_u:
            s = 1 - s
        if flip_v:
            t = 1 - t
        for i in range(rot % 4):
            s, t = t, 1 - s
        uv[loop.index].uv = (u0 + s * (u1 - u0), t)

def set_led(on):
    led = bpy.data.objects.get("ESP32-led")
    if led is None:
        return
    led.hide_viewport = not on
    led.hide_render = not on

def update_indicator(scene):
    screen = bpy.data.objects["SSD1306_screen"]
    bpm = float(screen.get("BPM", 72))
    if bpm <= 0:
        set_indicator(1)  # vide
        set_led(False)
        return
    fps = scene.render.fps / scene.render.fps_base
    time = scene.frame_current / fps
    beat_position = time * (bpm / 60.0)
    phase = beat_position % 1.0
    if phase < 0.15:
        set_indicator(0)  # plein
        set_led(True)
    else:
        set_indicator(1)  # vide
        set_led(False)

# Supprime un éventuel ancien handler portant ce nom
bpy.app.handlers.frame_change_post[:] = [h for h in bpy.app.handlers.frame_change_post if getattr(h, "__name__", "") != "update_indicator"]
# Ajoute le nouveau
bpy.app.handlers.frame_change_post.append(update_indicator)
# Met immédiatement l'affichage dans le bon état
update_indicator(bpy.context.scene)

led = bpy.data.objects["ESP32-led"]

# supprime l'ancien driver et d'éventuelles keyframes
for prop in ("hide_viewport", "hide_render"):
    try:
        led.driver_remove(prop)
    except Exception:
        pass

if led.animation_data:
    led.animation_data_clear()