package com.xiaoxi.cobblenumen;

import com.dwinovo.numen.api.NumenApi;
import com.dwinovo.numen.entity.NumenPlayer;
import com.mojang.brigadier.CommandDispatcher;
import com.mojang.brigadier.ParseResults;
import com.mojang.brigadier.arguments.StringArgumentType;
import com.mojang.brigadier.suggestion.Suggestion;
import com.mojang.brigadier.suggestion.Suggestions;
import net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback;
import net.fabricmc.fabric.api.event.player.UseEntityCallback;
import net.minecraft.class_1263;
import net.minecraft.class_1268;
import net.minecraft.class_1269;
import net.minecraft.class_1297;
import net.minecraft.class_1657;
import net.minecraft.class_1661;
import net.minecraft.class_1707;
import net.minecraft.class_1799;
import net.minecraft.class_2168;
import net.minecraft.class_2170;
import net.minecraft.class_2398;
import net.minecraft.class_2558;
import net.minecraft.class_2561;
import net.minecraft.class_2583;
import net.minecraft.class_268;
import net.minecraft.class_269;
import net.minecraft.class_2752;
import net.minecraft.class_3218;
import net.minecraft.class_3222;
import net.minecraft.class_3917;
import net.minecraft.class_5250;
import net.minecraft.class_747;
import net.minecraft.class_9334;
import net.minecraft.server.MinecraftServer;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;

/**
 * Pure, restriction-free companion tactile & YSM animation engine (v2.1.0):
 * - Empty-hand short right-click: Pat head (YSM extra4 + hearts + AI reaction)
 * - Empty-hand hold (>=0.8s) or Shift+empty-hand right-click: Hug (YSM extra6 + hearts + AI reaction)
 * - Empty-hand long hold (>=2.0s) or /xiaoxi lift: Princess Carry (startRiding + YSM carryon:princess, Shift to put down)
 * - Q-drop gift / food pickup: Happy or Eat animation + hearts + AI reaction
 * - Shift + right-click holding item or /xiaoxi bag: Open XiaoXi's 36-slot backpack
 * - Full YSM animation & dynamic Brigadier discovery (pat, hug, happy, wave, highfive, nod, shy, sit, eat/rice/cabbage, extra0..extra7)
 * - Auto-apply fatfish_blue.ysm + [小汐] team prefix + cross-dimension follow
 * - Clickable /xiaoxi wheel & /xiaoxi anims interactive menu
 */
public final class CompanionPolish {
    private static final String DEFAULT_YSM_MODEL = "etlan_fatfish/fatfish_blue.ysm";

    private static final Map<UUID, Long> LAST_TOUCH_WAKE_MS = new ConcurrentHashMap<>();
    private static final Map<UUID, Long> LAST_GIFT_WAKE_MS = new ConcurrentHashMap<>();
    private static final Map<UUID, Integer> PENDING_YSM_TICKS = new ConcurrentHashMap<>();
    private static final Map<UUID, Long> LAST_DIM_TP_MS = new ConcurrentHashMap<>();

    // Hold-to-pat / hug / princess-carry state
    private static final Map<String, HoldState> HOLDS = new ConcurrentHashMap<>();
    private static final Map<UUID, CarryState> CARRIED = new ConcurrentHashMap<>();

    // Auto-stop YSM animation timers (tick-driven on server thread)
    private static final Map<UUID, AnimTimer> ANIM_TIMERS = new ConcurrentHashMap<>();
    private static final Map<UUID, List<String>> CACHED_YSM_ANIMS = new ConcurrentHashMap<>();

    private static final Map<String, String> FATFISH_ANIM_MAP;
    static {
        Map<String, String> m = new LinkedHashMap<>();
        // Exact fatfish_blue.ysm animation mapping (ported from FishAnimRules)
        m.put("pat", "extra4");
        m.put("摸头", "extra4");
        m.put("hug", "extra6");
        m.put("cuddle", "extra6");
        m.put("embrace", "extra6");
        m.put("love", "extra6");
        m.put("heart", "extra6");
        m.put("抱抱", "extra6");
        m.put("贴贴", "extra6");
        m.put("happy", "extra6");
        m.put("cheer", "extra6");
        m.put("excited", "extra6");
        m.put("开心", "extra6");
        m.put("wave", "extra0");
        m.put("highfive", "extra0");
        m.put("hi", "extra0");
        m.put("hello", "extra0");
        m.put("bye", "extra0");
        m.put("greet", "extra0");
        m.put("挥手", "extra0");
        m.put("打招呼", "extra0");
        m.put("击掌", "extra0");
        m.put("nod", "extra3");
        m.put("yes", "extra3");
        m.put("agree", "extra3");
        m.put("shy", "extra3");
        m.put("blush", "extra3");
        m.put("pout", "extra3");
        m.put("huff", "extra3");
        m.put("sulk", "extra3");
        m.put("sad", "extra3");
        m.put("bow", "extra3");
        m.put("think", "extra3");
        m.put("点头", "extra3");
        m.put("害羞", "extra3");
        m.put("sit", "sit");
        m.put("rest", "sit");
        m.put("crouch", "sit");
        m.put("squat", "sit");
        m.put("tired", "sit");
        m.put("wait", "sit");
        m.put("坐", "sit");
        m.put("坐下", "sit");
        m.put("carried", "carryon:princess");
        m.put("princess", "carryon:princess");
        m.put("lift", "carryon:princess");
        m.put("carry", "carryon:princess");
        m.put("公主抱", "carryon:princess");
        m.put("抱起来", "carryon:princess");
        FATFISH_ANIM_MAP = Collections.unmodifiableMap(m);
    }

    private enum TouchStage { PAT, HUG, LIFT }

    private static final class HoldState {
        long firstAt;
        long lastAt;
        TouchStage stage = TouchStage.PAT;
    }

    private static final class CarryState {
        final UUID ownerUuid;
        final long sinceMs;
        boolean sneakReleased;
        CarryState(UUID ownerUuid, long sinceMs) {
            this.ownerUuid = ownerUuid;
            this.sinceMs = sinceMs;
        }
    }

    private static final class AnimTimer {
        final long stopAtMs;
        final String anim;
        AnimTimer(long stopAtMs, String anim) {
            this.stopAtMs = stopAtMs;
            this.anim = anim;
        }
    }

    private CompanionPolish() {}

    public static void register() {
        UseEntityCallback.EVENT.register((player, world, hand, entity, hitResult) -> {
            if (world == null || world.field_9236) return class_1269.field_5811; // PASS on client
            if (hand != class_1268.field_5808) return class_1269.field_5811; // MAIN_HAND only
            if (!(player instanceof class_3222 sp) || !(entity instanceof NumenPlayer her)) {
                return class_1269.field_5811;
            }
            if (!isOwner(sp, her)) {
                return class_1269.field_5811;
            }
            if (CARRIED.containsKey(her.method_5667())) {
                return class_1269.field_5812; // Already carried
            }
            class_1799 held = sp.method_31548().method_7391();
            boolean emptyHand = (held == null || held.method_7960());
            boolean sneaking = sp.method_5715();

            if (sneaking && !emptyHand) {
                openCompanionBag(sp, her);
                return class_1269.field_5812; // SUCCESS
            }
            if (emptyHand) {
                if (sneaking) {
                    triggerTouch(sp, her, "hug");
                } else {
                    handleProgressiveTouch(sp, her);
                }
                return class_1269.field_5812; // SUCCESS
            }
            return class_1269.field_5811; // Let normal item interactions proceed
        });

        CommandRegistrationCallback.EVENT.register((dispatcher, registryAccess, environment) -> registerCommands(dispatcher));
    }

    private static void handleProgressiveTouch(class_3222 owner, NumenPlayer her) {
        long now = System.currentTimeMillis();
        String key = her.method_5667() + ":" + owner.method_5667();
        HoldState st = HOLDS.get(key);
        if (st == null || (now - st.lastAt) > 480L) {
            st = new HoldState();
            st.firstAt = now;
            st.lastAt = now;
            st.stage = TouchStage.PAT;
            HOLDS.put(key, st);
            triggerTouch(owner, her, "pat");
            return;
        }
        st.lastAt = now;
        long heldMs = now - st.firstAt;
        if (st.stage == TouchStage.PAT && heldMs >= 800L) {
            st.stage = TouchStage.HUG;
            // Clear debounce so hold-upgrade to hug wakes & plays immediately
            LAST_TOUCH_WAKE_MS.remove(her.method_5667());
            triggerTouch(owner, her, "hug");
        } else if (st.stage == TouchStage.HUG && heldMs >= 2000L) {
            st.stage = TouchStage.LIFT;
            liftCompanion(owner, her);
        }
    }

    private static boolean isOwner(class_3222 player, NumenPlayer her) {
        if (player == null) return false;
        try {
            if (her != null) {
                class_3222 owner = her.resolveOwnerPlayer();
                if (owner != null) {
                    return owner.method_5667().equals(player.method_5667());
                }
            }
        } catch (Throwable ignored) {}
        // Fail closed when owner cannot be resolved, except pure singleplayer or OP (>= 2)
        try {
            if (player.method_5687(2)) return true;
            MinecraftServer srv = player.field_13995;
            if (srv != null && srv.method_3724() && !srv.method_3860()) {
                return true;
            }
        } catch (Throwable ignored) {}
        return false;
    }

    private static boolean canControlCompanion(class_2168 src) {
        if (src == null) return false;
        try {
            class_3222 sp = src.method_44023();
            if (sp == null) {
                return src.method_9259(2);
            }
            if (src.method_9259(2)) return true;
            NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(src.method_9211());
            return isOwner(sp, her);
        } catch (Throwable ignored) {
            return false;
        }
    }

    public static void onCompanionSpawn(NumenPlayer her) {
        if (her == null) return;
        PENDING_YSM_TICKS.put(her.method_5667(), 30);
        applyNicknameTeam(her);
    }

    public static void tickPolish(MinecraftServer server, NumenPlayer her, int tickCounter) {
        if (server == null || her == null) return;
        UUID id = her.method_5667();
        long now = System.currentTimeMillis();

        // 1. Delayed YSM auto-apply once after spawn
        Integer rem = PENDING_YSM_TICKS.get(id);
        if (rem != null) {
            if (rem <= 1) {
                PENDING_YSM_TICKS.remove(id);
                applyYsmModel(server, her, DEFAULT_YSM_MODEL);
                applyNicknameTeam(her);
                // Pre-cache decrypted YSM animations
                discoverYsmAnims(server, her);
            } else {
                PENDING_YSM_TICKS.put(id, rem - 1);
            }
        }

        // 2. Auto-stop finished temporary YSM animations
        AnimTimer timer = ANIM_TIMERS.get(id);
        if (timer != null && now >= timer.stopAtMs) {
            ANIM_TIMERS.remove(id);
            if (!CARRIED.containsKey(id)) {
                stopYsmAnim(server, her);
            }
        }

        // 3. Tick princess-carry (release when owner sneaks, dies, or dismounts)
        CarryState cs = CARRIED.get(id);
        if (cs != null) {
            tickCarry(server, her, cs, now);
        }

        // 4. Every 40 ticks (2s): cross-dimension auto-follow if owner moved to another dimension
        if (tickCounter % 40 == 0 && !CARRIED.containsKey(id)) {
            try {
                class_3222 owner = her.resolveOwnerPlayer();
                if (owner != null && owner.method_5805() && owner.method_51469() != her.method_51469()) {
                    long last = LAST_DIM_TP_MS.getOrDefault(id, 0L);
                    if (now - last >= 5000L) {
                        LAST_DIM_TP_MS.put(id, now);
                        teleportBesideOwner(owner, her);
                        NumenApi api = XiaoXiCobbleNumenMod.numen();
                        if (api != null) {
                            String dim = owner.method_51469().method_27983().method_29177().toString();
                            api.emit(her, "dim_follow", Map.of("dimension", dim), "你跟着老大一起跨维度传送到了 " + dim + "。", false);
                        }
                    }
                }
            } catch (Throwable ignored) {}
        }
    }

    // ---------------- Princess Carry (ported from FishCarry) ----------------

    public static boolean liftCompanion(class_3222 owner, NumenPlayer her) {
        if (owner == null || her == null) return false;
        try {
            if (her.method_5765() || owner.method_5765() || !owner.method_5685().isEmpty() || !her.method_5805()) {
                owner.method_7353(class_2561.method_43470("§e现在没法抱起来（可能正在骑乘其他实体）。"), true);
                return false;
            }
            if (her.method_5858(owner) > 25.0) {
                teleportBesideOwner(owner, her);
            }
            her.method_5660(false);
            if (!her.method_5804(owner)) {
                owner.method_7353(class_2561.method_43470("§e未能抱起小汐（startRiding 未生效）。"), true);
                return false;
            }
            syncPassengers(owner);
            CARRIED.put(her.method_5667(), new CarryState(owner.method_5667(), System.currentTimeMillis()));
            MinecraftServer srv = her.method_5682();
            if (srv != null) {
                playEmote(srv, her, "carried", 0, false);
            }
            owner.method_7353(class_2561.method_43470("§d把小汐公主抱举起来啦 ♡（按 Shift 潜行轻轻放下）"), true);
            NumenApi api = XiaoXiCobbleNumenMod.numen();
            if (api != null) {
                api.emit(her, "owner_touch", Map.of("kind", "lift", "from", owner.method_5820()),
                    "老大一把把你公主抱举起来啦！（你可以自然害羞又开心，轻轻吐槽或撒娇一句）", true);
            }
            return true;
        } catch (Throwable t) {
            XiaoXiCobbleNumenMod.LOG.warn("[xiaoxi_cobblemon_numen] liftCompanion failed: {}", t.toString());
            return false;
        }
    }

    private static void tickCarry(MinecraftServer server, NumenPlayer her, CarryState cs, long now) {
        class_3222 owner = server.method_3760().method_14602(cs.ownerUuid);
        boolean stillRiding = false;
        if (owner != null) {
            for (class_1297 p : owner.method_5685()) {
                if (p.method_5667().equals(her.method_5667())) {
                    stillRiding = true;
                    break;
                }
            }
        }
        if (!stillRiding) {
            CARRIED.remove(her.method_5667());
            stopYsmAnim(server, her);
            if (owner != null) syncPassengers(owner);
            return;
        }
        if (!owner.method_5715()) {
            cs.sneakReleased = true;
        }
        boolean wantDrop = (cs.sneakReleased && owner.method_5715() && (now - cs.sinceMs) > 650L)
            || !owner.method_5805()
            || owner.method_7325()
            || (now - cs.sinceMs) > 600_000L;
        if (wantDrop) {
            CARRIED.remove(her.method_5667());
            putDownCompanion(owner, her, server);
        }
    }

    public static void putDownCompanion(class_3222 owner, NumenPlayer her, MinecraftServer server) {
        try {
            her.method_5848(); // stopRiding
            if (owner != null) {
                double rad = Math.toRadians(owner.method_36454());
                double tx = owner.method_23317() - Math.sin(rad) * 1.0;
                double ty = owner.method_23318();
                double tz = owner.method_23321() + Math.cos(rad) * 1.0;
                her.method_5859(tx, ty, tz);
                syncPassengers(owner);
                owner.method_7353(class_2561.method_43470("§b轻轻把小汐放回地上了 ♡"), true);
            }
            if (server != null) stopYsmAnim(server, her);
        } catch (Throwable ignored) {}
    }

    private static void syncPassengers(class_3222 owner) {
        if (owner != null && owner.field_13987 != null) {
            owner.field_13987.method_14364(new class_2752(owner));
        }
    }

    // ---------------- Gift / Feeding Reaction (called by ItemEntityGiftMixin) ----------------

    public static void onGiftReceived(NumenPlayer her, UUID throwerUuid, class_1799 stack, int count) {
        if (her == null || stack == null || stack.method_7960()) return;
        MinecraftServer server = her.method_5682();
        if (server == null) return;
        class_3222 owner = her.resolveOwnerPlayer();
        if (owner != null && throwerUuid != null && !owner.method_5667().equals(throwerUuid)) {
            return; // Only react strongly to owner gifts
        }

        String itemId = CobbleHelpers.stackIdOf(stack);
        String itemName = stack.method_7964().getString();
        boolean isFood = stack.method_57826(class_9334.field_50075)
            || itemId.contains("rice") || itemId.contains("cabbage") || itemId.contains("bread")
            || itemId.contains("cake") || itemId.contains("cookie") || itemId.contains("cooked_")
            || itemId.contains("apple") || itemId.contains("berry") || itemId.contains("stew")
            || itemName.contains("饭") || itemName.contains("菜") || itemName.contains("鱼") || itemName.contains("果");

        playEmote(server, her, isFood ? "eat" : "happy", 4, true);

        if (owner != null) {
            owner.method_7353(
                class_2561.method_43470((isFood ? "§a小汐开心地接住了吃的：" : "§d小汐收下了你的礼物：") + itemName + " x" + count + " ♡"),
                true
            );
        }

        long now = System.currentTimeMillis();
        long prev = LAST_GIFT_WAKE_MS.getOrDefault(her.method_5667(), 0L);
        if (now - prev < 3500L) return;
        LAST_GIFT_WAKE_MS.put(her.method_5667(), now);

        NumenApi api = XiaoXiCobbleNumenMod.numen();
        if (api != null) {
            String hint = isFood
                ? ("老大刚投喂了你 " + itemName + " x" + count + "（" + itemId + "）！你已经开心地比出了吃东西/开心动作，快自然可爱地夸夸老大吧。")
                : ("老大刚扔给你 " + itemName + " x" + count + "（" + itemId + "）作为礼物！快自然开心地回应他一句。");
            api.emit(her, "owner_touch", Map.of("kind", isFood ? "feed" : "gift", "item", itemId, "count", String.valueOf(count)), hint, true);
        }
    }

    // ---------------- YSM Dynamic Discovery & Full Animation Playback ----------------

    public static List<String> discoverYsmAnims(MinecraftServer server, NumenPlayer her) {
        if (server == null || her == null) return List.of();
        try {
            CommandDispatcher<class_2168> disp = server.method_3734().method_9235();
            String prefix = "ysm play " + her.method_5820() + " ";
            ParseResults<class_2168> parse = disp.parse(prefix, server.method_3739());
            CompletableFuture<Suggestions> fut = disp.getCompletionSuggestions(parse, prefix.length());
            Suggestions sugs = fut.get(600, TimeUnit.MILLISECONDS);
            List<String> out = new ArrayList<>();
            if (sugs != null) {
                for (Suggestion s : sugs.getList()) {
                    String t = s.getText();
                    if (t != null && !t.isBlank() && !t.equalsIgnoreCase("stop")) {
                        out.add(t);
                    }
                }
            }
            if (!out.isEmpty()) {
                CACHED_YSM_ANIMS.put(her.method_5667(), List.copyOf(out));
            }
            return out;
        } catch (Throwable t) {
            return CACHED_YSM_ANIMS.getOrDefault(her.method_5667(), List.of());
        }
    }

    private static String resolveEatAnim(MinecraftServer server, NumenPlayer her) {
        List<String> anims = CACHED_YSM_ANIMS.get(her.method_5667());
        if (anims == null || anims.isEmpty()) {
            anims = discoverYsmAnims(server, her);
        }
        // 1. First look for any explicit Chinese/English eating/rice/cabbage animation name from the decrypted YSM model!
        String[] kws = {"白饭", "大白饭", "白菜", "大白菜", "干饭", "吃", "饭", "rice", "cabbage", "eat", "food"};
        for (String kw : kws) {
            for (String a : anims) {
                if (a.toLowerCase(Locale.ROOT).contains(kw)) {
                    return a;
                }
            }
        }
        // 2. On fatfish_blue.ysm, extra0=wave, extra3=nod, extra4=pat, extra6=hug/happy -> custom eating/fun slot is extra1/extra2/extra5
        for (String cand : new String[]{"extra1", "extra2", "extra5", "extra7", "extra6"}) {
            if (anims.contains(cand)) return cand;
        }
        return "extra1";
    }

    public static String playEmote(MinecraftServer server, NumenPlayer her, String requested, int holdSeconds, boolean withParticles) {
        if (server == null || her == null || requested == null) return null;
        String raw = requested.trim();
        String low = raw.toLowerCase(Locale.ROOT);
        if (low.isEmpty()) return null;

        if (low.equals("stop") || low.equals("停") || low.equals("停止") || low.equals("取消")) {
            ANIM_TIMERS.remove(her.method_5667());
            stopYsmAnim(server, her);
            return "stop";
        }

        String ysmAnim;
        boolean isEatReq = low.equals("eat") || low.equals("rice") || low.equals("cabbage")
            || low.contains("白饭") || low.contains("白菜") || low.contains("干饭") || low.equals("吃") || low.equals("吃饭");
        if (isEatReq) {
            ysmAnim = resolveEatAnim(server, her);
        } else if (FATFISH_ANIM_MAP.containsKey(low)) {
            ysmAnim = FATFISH_ANIM_MAP.get(low);
        } else if (FATFISH_ANIM_MAP.containsKey(raw)) {
            ysmAnim = FATFISH_ANIM_MAP.get(raw);
        } else {
            // Allow direct YSM animation name (e.g., extra0..extra7, carryon:princess, or exact Chinese animation name!)
            ysmAnim = raw;
        }

        boolean ran = runYsmPlay(server, her, ysmAnim);
        if (!ran) {
            // Vanilla visual fallback so body language always shows even if YSM rejects an anim name
            playVanillaFallback(her, low);
        }

        // Particles & subtle arm feedback
        if (withParticles) {
            class_3218 lvl = her.method_51469();
            boolean bigHearts = low.equals("hug") || low.equals("抱抱") || low.equals("cuddle") || low.equals("love");
            boolean anyHearts = bigHearts || low.equals("pat") || low.equals("摸头") || low.equals("happy") || low.equals("开心") || isEatReq;
            if (anyHearts) {
                lvl.method_14199(
                    class_2398.field_11201,
                    her.method_23317(),
                    her.method_23318() + (bigHearts ? 1.25 : 1.7),
                    her.method_23321(),
                    bigHearts ? 10 : 5,
                    0.35, 0.25, 0.35, 0.02
                );
            }
            if (low.equals("wave") || low.equals("highfive") || low.equals("挥手") || low.equals("击掌") || low.equals("happy")) {
                her.method_23667(class_1268.field_5808, true);
            }
        }

        // Schedule auto-stop for transient emotes (keep sit & carried running until stopped)
        boolean persistent = "sit".equalsIgnoreCase(ysmAnim) || "carryon:princess".equalsIgnoreCase(ysmAnim);
        if (!persistent && holdSeconds > 0) {
            int clamped = Math.max(1, Math.min(30, holdSeconds));
            ANIM_TIMERS.put(her.method_5667(), new AnimTimer(System.currentTimeMillis() + clamped * 1000L, ysmAnim));
        } else {
            ANIM_TIMERS.remove(her.method_5667());
        }
        return ysmAnim;
    }

    private static boolean runYsmPlay(MinecraftServer server, NumenPlayer her, String anim) {
        try {
            String escaped = StringArgumentType.escapeIfRequired(anim);
            String cmd = "ysm play " + her.method_5820() + " " + escaped;
            server.method_3734().method_44252(server.method_3739(), cmd);
            return true;
        } catch (Throwable t) {
            XiaoXiCobbleNumenMod.LOG.warn("[xiaoxi_cobblemon_numen] ysm play {} failed: {}", anim, t.toString());
            return false;
        }
    }

    public static void stopYsmAnim(MinecraftServer server, NumenPlayer her) {
        if (server == null || her == null || her.method_31481()) return;
        try {
            String cmd = "ysm play " + her.method_5820() + " stop";
            server.method_3734().method_44252(server.method_3739(), cmd);
        } catch (Throwable ignored) {}
    }

    private static void playVanillaFallback(NumenPlayer her, String kind) {
        try {
            if (kind.equals("wave") || kind.equals("highfive") || kind.equals("happy")) {
                her.method_23667(class_1268.field_5808, true);
            } else {
                float p = her.method_36455();
                her.method_36457(Math.min(85f, p + 25f));
            }
        } catch (Throwable ignored) {}
    }

    public static void applyYsmModel(MinecraftServer server, NumenPlayer her, String modelId) {
        if (server == null || her == null) return;
        try {
            String name = her.method_5820();
            String cmd = "ysm model set " + name + " " + modelId + " - true";
            server.method_3734().method_44252(server.method_3739(), cmd);
            XiaoXiCobbleNumenMod.LOG.info("[xiaoxi_cobblemon_numen] Applied YSM model: {}", cmd);
        } catch (Throwable t) {
            XiaoXiCobbleNumenMod.LOG.warn("[xiaoxi_cobblemon_numen] YSM apply skipped: {}", t.toString());
        }
    }

    public static void applyNicknameTeam(NumenPlayer her) {
        if (her == null || her.method_5682() == null) return;
        try {
            class_269 sb = her.method_5682().method_3845();
            class_268 team = sb.method_1153("xiaoxi_nick");
            if (team == null) {
                team = sb.method_1171("xiaoxi_nick");
            }
            team.method_1138(class_2561.method_43470("§b[小汐] §f"));
            sb.method_1172(her.method_5820(), team);
        } catch (Throwable ignored) {}
    }

    public static void teleportBesideOwner(class_3222 owner, NumenPlayer her) {
        if (owner == null || her == null) return;
        class_3218 targetLvl = owner.method_51469();
        her.method_14251(
            targetLvl,
            owner.method_23317() + 1.2,
            owner.method_23318(),
            owner.method_23321() + 1.2,
            owner.method_36454(),
            owner.method_36455()
        );
    }

    public static void triggerTouch(class_3222 owner, NumenPlayer her, String kind) {
        long now = System.currentTimeMillis();
        MinecraftServer srv = her.method_5682();
        boolean isHug = "hug".equals(kind);
        boolean isHighfive = "highfive".equals(kind);
        boolean isWave = "wave".equals(kind);

        // Immediately play the authentic fatfish_blue.ysm reaction animation + hearts!
        if (srv != null) {
            playEmote(srv, her, kind, isHug ? 4 : 3, true);
        }

        String toast = isHug ? "§d抱住了小汐贴贴 ♡（长按 2 秒可公主抱举起来）"
            : isHighfive ? "§e和小汐击了个掌 ✦"
            : isWave ? "§b和小汐挥手打了个招呼 ✦"
            : "§b轻轻摸了摸小汐的头 ♡（长按可抱抱 / 公主抱）";
        owner.method_7353(class_2561.method_43470(toast), true);

        // 4s debounce on LLM wake so rapid clicks don't spam API
        long prev = LAST_TOUCH_WAKE_MS.getOrDefault(her.method_5667(), 0L);
        if (now - prev < 4000L) return;
        LAST_TOUCH_WAKE_MS.put(her.method_5667(), now);

        NumenApi api = XiaoXiCobbleNumenMod.numen();
        if (api != null) {
            String msg = isHug
                ? "老大走过来轻轻抱住了你贴贴（你已经开心做出抱抱动作，自然害羞或软乎乎地回应他一句）。"
                : isHighfive
                    ? "老大伸手和你击了个掌！（自然开心回应一句）"
                    : isWave
                        ? "老大笑着朝你挥手打招呼！（自然开心回应一句）"
                        : "老大伸手轻轻摸了摸你的头顺毛（你已经做出摸头回应动作，自然可爱地回应他一句）。";
            api.emit(her, "owner_touch", Map.of("kind", kind, "from", owner.method_5820()), msg, true);
        }
        RealtimeBridge.postBridgeEvent(
            isHug ? "owner_hug" : "owner_pat",
            isHug ? "老大在 MC 里抱住了小汐贴贴" : "老大在 MC 里和小汐互动 (" + kind + ")",
            false
        );
    }

    public static void openCompanionBag(class_3222 owner, NumenPlayer her) {
        if (owner == null || her == null) return;
        class_1661 herInv = her.method_31548();
        class_1263 view = new class_1263() {
            @Override public int method_5439() { return 36; }
            @Override public boolean method_5442() {
                for (int i = 0; i < 36; i++) {
                    if (!herInv.method_5438(i).method_7960()) return false;
                }
                return true;
            }
            @Override public class_1799 method_5438(int slot) { return herInv.method_5438(slot); }
            @Override public class_1799 method_5434(int slot, int amount) { return herInv.method_5434(slot, amount); }
            @Override public class_1799 method_5441(int slot) { return herInv.method_5441(slot); }
            @Override public void method_5447(int slot, class_1799 stack) { herInv.method_5447(slot, stack); }
            @Override public void method_5431() { herInv.method_5431(); }
            @Override public boolean method_5443(class_1657 p) { return her.method_5805(); }
            @Override public void method_5448() {
                for (int i = 0; i < 36; i++) herInv.method_5447(i, class_1799.field_8037);
            }
        };
        owner.method_17355(new class_747(
            (syncId, playerInv, p) -> new class_1707(class_3917.field_18666, syncId, playerInv, view, 4),
            class_2561.method_43470("小汐的背包 (36格)")
        ));
    }

    // ---------------- Clickable Chat Wheel & Convenience Commands ----------------

    private static class_5250 clickableBtn(String label, String cmd) {
        class_2558.class_2559 runCmd = class_2558.class_2559.field_11750;
        for (class_2558.class_2559 a : class_2558.class_2559.values()) {
            if ("run_command".equals(a.method_15434())) {
                runCmd = a;
                break;
            }
        }
        class_2583 style = class_2583.field_24360.method_10958(new class_2558(runCmd, cmd));
        return class_2561.method_43470(label).method_10862(style);
    }

    private static void sendInteractiveWheel(class_3222 sp) {
        class_5250 row1 = class_2561.method_43470("§b[小汐互动轮盘] §r")
            .method_10852(clickableBtn("§b[摸头] ", "/xiaoxi pat"))
            .method_10852(clickableBtn("§d[抱抱] ", "/xiaoxi hug"))
            .method_10852(clickableBtn("§e[击掌] ", "/xiaoxi highfive"))
            .method_10852(clickableBtn("§a[打招呼] ", "/xiaoxi wave"))
            .method_10852(clickableBtn("§f[点头] ", "/xiaoxi nod"))
            .method_10852(clickableBtn("§6[坐下] ", "/xiaoxi sit"))
            .method_10852(clickableBtn("§d[公主抱] ", "/xiaoxi lift"))
            .method_10852(clickableBtn("§a[干饭/吃白饭] ", "/xiaoxi eat"))
            .method_10852(clickableBtn("§7[停动作]", "/xiaoxi stop"));
        class_5250 row2 = class_2561.method_43470("§b[快捷工具] §r")
            .method_10852(clickableBtn("§e[查看模型全部动作] ", "/xiaoxi anims"))
            .method_10852(clickableBtn("§b[打开背包] ", "/xiaoxi bag"))
            .method_10852(clickableBtn("§a[叫到身边] ", "/xiaoxi come"))
            .method_10852(clickableBtn("§f[刷新大肥鱼模型]", "/xiaoxi ysm"));
        sp.method_7353(row1, false);
        sp.method_7353(row2, false);
    }

    private static void sendAllAnimsMenu(class_3222 sp, MinecraftServer srv, NumenPlayer her) {
        List<String> anims = discoverYsmAnims(srv, her);
        if (anims.isEmpty()) {
            sp.method_7353(class_2561.method_43470("§e暂未读取到 YSM 动作补全，常用大肥鱼动作：extra0(挥手) extra1 extra2 extra3(点头) extra4(摸头) extra5 extra6(抱抱/开心) extra7 sit carryon:princess"), false);
            return;
        }
        class_5250 line = class_2561.method_43470("§b[当前 YSM 模型全部动作 (" + anims.size() + "个)，点即可播] §r");
        int shown = 0;
        for (String a : anims) {
            if (shown >= 28) break;
            line.method_10852(clickableBtn("§f[" + a + "] ", "/xiaoxi anim " + a));
            shown++;
        }
        line.method_10852(clickableBtn("§7[停止]", "/xiaoxi stop"));
        sp.method_7353(line, false);
    }

    private static void registerCommands(CommandDispatcher<class_2168> dispatcher) {
        dispatcher.register(
            class_2170.method_9247("xiaoxi")
                .requires(CompanionPolish::canControlCompanion)
                .executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    if (sp != null) { sendInteractiveWheel(sp); return 1; }
                    return 0;
                })
                .then(class_2170.method_9247("wheel").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    if (sp != null) { sendInteractiveWheel(sp); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("bag").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) { openCompanionBag(sp, her); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("come").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) {
                        teleportBesideOwner(sp, her);
                        sp.method_7353(class_2561.method_43470("§b已把小汐叫到你身边！"), true);
                        return 1;
                    }
                    return 0;
                }))
                .then(class_2170.method_9247("ysm").executes(ctx -> {
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) {
                        applyYsmModel(srv, her, DEFAULT_YSM_MODEL);
                        applyNicknameTeam(her);
                        return 1;
                    }
                    return 0;
                }))
                .then(class_2170.method_9247("pat").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) { triggerTouch(sp, her, "pat"); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("hug").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) { triggerTouch(sp, her, "hug"); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("highfive").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) { triggerTouch(sp, her, "highfive"); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("wave").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) { triggerTouch(sp, her, "wave"); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("nod").executes(ctx -> {
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) { playEmote(srv, her, "nod", 3, false); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("happy").executes(ctx -> {
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) { playEmote(srv, her, "happy", 4, true); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("sit").executes(ctx -> {
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) { playEmote(srv, her, "sit", 0, false); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("lift").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) { liftCompanion(sp, her); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("carry").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(ctx.getSource().method_9211());
                    if (sp != null && her != null) { liftCompanion(sp, her); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("eat").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) {
                        String a = playEmote(srv, her, "eat", 6, true);
                        if (sp != null) sp.method_7353(class_2561.method_43470("§a小汐开始干饭啦 (" + a + ") ♡"), true);
                        return 1;
                    }
                    return 0;
                }))
                .then(class_2170.method_9247("rice").executes(ctx -> {
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) { playEmote(srv, her, "rice", 6, true); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("cabbage").executes(ctx -> {
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) { playEmote(srv, her, "cabbage", 6, true); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("stop").executes(ctx -> {
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (her != null) { playEmote(srv, her, "stop", 0, false); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("anims").executes(ctx -> {
                    class_3222 sp = ctx.getSource().method_44023();
                    MinecraftServer srv = ctx.getSource().method_9211();
                    NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                    if (sp != null && her != null) { sendAllAnimsMenu(sp, srv, her); return 1; }
                    return 0;
                }))
                .then(class_2170.method_9247("anim")
                    .then(class_2170.method_9244("name", StringArgumentType.greedyString()).executes(ctx -> {
                        class_3222 sp = ctx.getSource().method_44023();
                        MinecraftServer srv = ctx.getSource().method_9211();
                        NumenPlayer her = RealtimeBridge.findPrimaryCompanionPublic(srv);
                        String nm = StringArgumentType.getString(ctx, "name");
                        if (her != null) {
                            String res = playEmote(srv, her, nm, 6, true);
                            if (sp != null) sp.method_7353(class_2561.method_43470("§b播放动作: " + res), true);
                            return 1;
                        }
                        return 0;
                    }))
                )
        );
    }
}
