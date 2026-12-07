package com.xiaoxi.cobblenumen;

import com.cobblemon.mod.common.Cobblemon;
import com.cobblemon.mod.common.api.battles.model.PokemonBattle;
import com.cobblemon.mod.common.api.battles.model.actor.BattleActor;
import com.cobblemon.mod.common.api.moves.Move;
import com.cobblemon.mod.common.api.storage.party.PlayerPartyStore;
import com.cobblemon.mod.common.api.storage.pc.PCBox;
import com.cobblemon.mod.common.api.storage.pc.PCStore;
import com.cobblemon.mod.common.battles.ActiveBattlePokemon;
import com.cobblemon.mod.common.battles.BattleRegistry;
import com.cobblemon.mod.common.battles.pokemon.BattlePokemon;
import com.cobblemon.mod.common.entity.pokemon.PokemonEntity;
import com.cobblemon.mod.common.pokemon.Pokemon;
import com.dwinovo.numen.api.NumenApi;
import com.dwinovo.numen.entity.NumenPlayer;
import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.minecraft.class_243;
import net.minecraft.class_3218;
import net.minecraft.class_3222;
import net.minecraft.server.MinecraftServer;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class RealtimeBridge {
    private static final Path MEMORY_DIR = Path.of(System.getProperty("user.home"), ".xiaoxi-memory");
    private static final Path SNAPSHOT_PATH = MEMORY_DIR.resolve("mc_realtime_snapshot.json");
    private static final Path SNAPSHOT_TMP = MEMORY_DIR.resolve("mc_realtime_snapshot.json.tmp");
    private static final Path INBOX_PATH = MEMORY_DIR.resolve("mc_cmd_inbox.jsonl");
    private static final Path INBOX_DRAIN = MEMORY_DIR.resolve("mc_cmd_inbox.processing.jsonl");
    private static final String BRIDGE_EVENT_URL = "http://127.0.0.1:3018/api/numen_mc/event";

    private static final Gson GSON = new GsonBuilder().disableHtmlEscaping().create();
    private static final HttpClient HTTP = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(3))
        .build();
    private static final ExecutorService IO_EXEC = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "xiaoxi-cobble-bridge-io");
        t.setDaemon(true);
        return t;
    });

    private static final Map<UUID, NumenPlayer> ACTIVE_COMPANIONS = new ConcurrentHashMap<>();
    private static final Set<UUID> ALERTED_SHINY_ENTITIES = Collections.synchronizedSet(new HashSet<>());
    private static final Set<UUID> KNOWN_OWNED_POKEMON = Collections.synchronizedSet(new HashSet<>());
    private static volatile boolean ownedSeeded = false;
    private static volatile boolean sleepRuleChecked = false;
    private static volatile boolean ownerWasSleeping = false;
    private static int tickCounter = 0;

    private RealtimeBridge() {}

    public static void onCompanionSpawn(NumenPlayer her) {
        if (her == null) return;
        ACTIVE_COMPANIONS.put(her.method_5667(), her);
        CompanionPolish.onCompanionSpawn(her);
        XiaoXiCobbleNumenMod.LOG.info("[xiaoxi_cobblemon_numen] Companion spawned: {} ({})",
            her.method_5477().getString(), her.method_5667());
    }

    public static void onCompanionRemove(NumenPlayer her) {
        if (her == null) return;
        ACTIVE_COMPANIONS.remove(her.method_5667());
    }

    public static void onServerStopping(MinecraftServer server) {
        ACTIVE_COMPANIONS.clear();
        ownedSeeded = false;
        sleepRuleChecked = false;
        ownerWasSleeping = false;
        KNOWN_OWNED_POKEMON.clear();
        ALERTED_SHINY_ENTITIES.clear();
    }

    public static void onServerTick(MinecraftServer server) {
        if (server == null) return;
        tickCounter++;

        // 0. Every tick: lightweight YSM delayed apply & cross-dimension follow
        try {
            NumenPlayer herTick = findPrimaryCompanion(server);
            if (herTick != null) {
                CompanionPolish.tickPolish(server, herTick, tickCounter);
            }
        } catch (Throwable ignored) {}

        // 1. Every 20 ticks (1s): poll QQ command inbox + handle co-sleeping seamlessly!
        if (tickCounter % 20 == 0) {
            try {
                NumenPlayer her = findPrimaryCompanion(server);
                if (her != null) {
                    if (!sleepRuleChecked) {
                        sleepRuleChecked = true;
                        CobbleHelpers.ensureFriendlySleepGamerule(server);
                    }
                    checkOwnerCoSleep(her);
                    pollCommandInbox(her);
                }
            } catch (Throwable t) {
                XiaoXiCobbleNumenMod.LOG.warn("[xiaoxi_cobblemon_numen] Tick20 error: {}", t.toString());
            }
        }

        // 2. Every 60 ticks (3s): write mc_realtime_snapshot.json & check shiny/catch events!
        if (tickCounter % 60 == 0) {
            try {
                NumenPlayer her = findPrimaryCompanion(server);
                if (her != null) {
                    writeSnapshotAndCheckAlerts(server, her);
                }
            } catch (Throwable t) {
                XiaoXiCobbleNumenMod.LOG.warn("[xiaoxi_cobblemon_numen] Snapshot tick error: {}", t.toString());
            }
        }
    }

    private static NumenPlayer findPrimaryCompanion(MinecraftServer server) {
        // Prefer tracked spawned companions that are still alive
        for (NumenPlayer p : ACTIVE_COMPANIONS.values()) {
            if (p != null && p.method_5805() && p.method_5682() == server) {
                return p;
            }
        }
        // Fallback: scan server player list for any NumenPlayer
        if (server.method_3760() != null) {
            for (class_3222 sp : server.method_3760().method_14571()) {
                if (sp instanceof NumenPlayer np && np.method_5805()) {
                    ACTIVE_COMPANIONS.put(np.method_5667(), np);
                    return np;
                }
            }
        }
        return null;
    }

    private static void checkOwnerCoSleep(NumenPlayer her) {
        try {
            class_3222 owner = her.resolveOwnerPlayer();
            if (owner == null || owner.method_37908() != her.method_37908()) {
                ownerWasSleeping = false;
                return;
            }
            boolean sleepingNow = owner.method_6113();
            if (sleepingNow && !ownerWasSleeping && !her.method_6113()) {
                var freeBed = CobbleHelpers.findNearestFreeBedHead(her.method_37908(), owner.method_24515(), 14);
                if (freeBed != null) {
                    double dist = Math.sqrt(her.method_24515().method_10262(freeBed));
                    if (dist <= 6.0) {
                        // Directly hop into the adjacent bed beside owner!
                        her.method_7269(freeBed);
                        XiaoXiCobbleNumenMod.LOG.info("[xiaoxi_cobblemon_numen] Auto co-slept beside owner at ({},{},{})",
                            freeBed.method_10263(), freeBed.method_10264(), freeBed.method_10260());
                    } else if (dist <= 28.0) {
                        NumenApi api = XiaoXiCobbleNumenMod.numen();
                        if (api != null) {
                            api.emit(
                                her,
                                "cobble_alert",
                                Map.of("kind", "owner_sleeping"),
                                "老大刚躺上床睡觉了！旁边 (" + freeBed.method_10263() + "," + freeBed.method_10264() + "," + freeBed.method_10260()
                                    + ") 有一张空床，快走过去调用 cobble.mon.sleep_with_owner() 陪他一起睡！",
                                true
                            );
                        }
                    }
                }
            }
            ownerWasSleeping = sleepingNow;
        } catch (Throwable ignored) {}
    }

    private static void pollCommandInbox(NumenPlayer her) {
        if (!Files.exists(INBOX_PATH)) return;
        NumenApi api = XiaoXiCobbleNumenMod.numen();
        if (api == null) return;
        try {
            if (Files.size(INBOX_PATH) == 0L) return;
            Files.move(INBOX_PATH, INBOX_DRAIN, StandardCopyOption.REPLACE_EXISTING);
            List<String> lines = Files.readAllLines(INBOX_DRAIN, StandardCharsets.UTF_8);
            Files.deleteIfExists(INBOX_DRAIN);
            for (String raw : lines) {
                String line = raw == null ? "" : raw.trim();
                if (line.isEmpty()) continue;
                String id = "qq-" + System.currentTimeMillis();
                String from = "主人(QQ)";
                String text = line;
                try {
                    JsonObject obj = JsonParser.parseString(line).getAsJsonObject();
                    if (obj.has("id")) id = obj.get("id").getAsString();
                    if (obj.has("from")) from = obj.get("from").getAsString();
                    if (obj.has("text")) text = obj.get("text").getAsString();
                } catch (Throwable ignored) {}
                if (text.isBlank()) continue;

                Map<String, String> attrs = new HashMap<>();
                attrs.put("id", id);
                attrs.put("from", from);
                attrs.put("source", "qq_bridge");
                String body = "[来自QQ的" + from + "最高优先级指令，请立即响应执行，完成或遇阻后可调用 cobble.mon.notify_qq 汇报] " + text;
                api.emit(her, "qq_order", attrs, body, true);
                XiaoXiCobbleNumenMod.LOG.info("[xiaoxi_cobblemon_numen] Dispatched URGENT qq_order ({}): {}", id, text);
            }
        } catch (Throwable t) {
            XiaoXiCobbleNumenMod.LOG.warn("[xiaoxi_cobblemon_numen] Failed draining inbox: {}", t.toString());
        }
    }

    private static void writeSnapshotAndCheckAlerts(MinecraftServer server, NumenPlayer her) {
        class_3218 lvl = her.method_51469();
        class_243 pos = her.method_19538();

        Map<String, Object> snap = new LinkedHashMap<>();
        snap.put("ts", System.currentTimeMillis() / 1000.0);
        snap.put("companion_uuid", her.method_5667().toString());
        snap.put("companion_name", her.method_5477().getString());
        snap.put("world_name", server.method_27728() != null ? server.method_27728().method_150() : "unknown");
        snap.put("dimension", lvl.method_27983().method_29177().toString());
        snap.put("biome", lvl.method_23753(her.method_24515()).method_55840());
        snap.put("time_of_day", lvl.method_8532() % 24000L);
        snap.put("weather", lvl.method_8546() ? "thunder" : (lvl.method_8419() ? "rain" : "clear"));
        snap.put("x", Math.round(pos.field_1352 * 10.0) / 10.0);
        snap.put("y", Math.round(pos.field_1351 * 10.0) / 10.0);
        snap.put("z", Math.round(pos.field_1350 * 10.0) / 10.0);
        snap.put("hp", Math.round(her.method_6032() * 10.0) / 10.0);
        snap.put("max_hp", Math.round(her.method_6063() * 10.0) / 10.0);
        snap.put("food", her.method_7344().method_7586());
        snap.put("pokeballs_total", CobbleHelpers.countPokeBalls(her));
        snap.put("cobble_items", CobbleHelpers.summarizeCobbleInventory(her));

        // Party + catch detection
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        List<Map<String, Object>> partyList = new ArrayList<>();
        List<Pokemon> allOwned = new ArrayList<>();
        for (int i = 0; i < 6; i++) {
            Pokemon p = party.get(i);
            if (p == null) continue;
            allOwned.add(p);
            Map<String, Object> pm = new LinkedHashMap<>();
            pm.put("slot", i + 1);
            pm.put("species", p.getSpecies().getName());
            pm.put("display_name", CobbleHelpers.speciesDisplay(p));
            pm.put("level", p.getLevel());
            pm.put("hp", p.getCurrentHealth());
            pm.put("max_hp", p.getMaxHealth());
            pm.put("fainted", p.isFainted());
            pm.put("shiny", p.getShiny());
            pm.put("types", CobbleHelpers.typesOf(p));
            pm.put("held_item", CobbleHelpers.stackIdOf(p.heldItem()));
            pm.put("sent_out", p.getEntity() != null);
            pm.put("can_evolve", CobbleHelpers.hasPendingEvolution(p));
            List<String> moves = new ArrayList<>();
            for (Move m : p.getMoveSet().getMoves()) {
                moves.add(m.getName());
            }
            pm.put("moves", moves);
            partyList.add(pm);
        }
        snap.put("party", partyList);

        // PC count + track owned UUIDs for new-catch alerts
        int pcCount = 0;
        try {
            PCStore pc = Cobblemon.INSTANCE.getStorage().getPC(her);
            for (PCBox box : pc.getBoxes()) {
                for (int s = 0; s < 30; s++) {
                    Pokemon p = box.get(s);
                    if (p != null) {
                        pcCount++;
                        allOwned.add(p);
                    }
                }
            }
        } catch (Throwable ignored) {}
        snap.put("pc_count", pcCount);

        if (!ownedSeeded) {
            for (Pokemon p : allOwned) KNOWN_OWNED_POKEMON.add(p.getUuid());
            ownedSeeded = true;
        } else {
            for (Pokemon p : allOwned) {
                if (KNOWN_OWNED_POKEMON.add(p.getUuid())) {
                    Map<String, Object> ev = new LinkedHashMap<>();
                    ev.put("type", "pokemon_caught");
                    ev.put("species", p.getSpecies().getName());
                    ev.put("display_name", CobbleHelpers.speciesDisplay(p));
                    ev.put("level", p.getLevel());
                    ev.put("shiny", p.getShiny());
                    ev.put("legendary", p.isLegendary() || p.isMythical() || p.isUltraBeast());
                    ev.put("x", Math.round(pos.field_1352));
                    ev.put("y", Math.round(pos.field_1351));
                    ev.put("z", Math.round(pos.field_1350));
                    postEventAsync(ev);
                }
            }
        }

        // Active Battle status
        PokemonBattle battle = BattleRegistry.getBattleByParticipatingPlayer(her);
        if (battle != null && !battle.getEnded()) {
            Map<String, Object> bm = new LinkedHashMap<>();
            bm.put("in_battle", true);
            bm.put("turn", battle.getTurn());
            bm.put("is_wild", battle.isPvW());
            BattleActor selfActor = battle.getActor(her);
            bm.put("must_choose", selfActor != null && selfActor.getMustChoose());
            List<String> foes = new ArrayList<>();
            for (BattleActor actor : battle.getActors()) {
                if (selfActor != null && actor == selfActor) continue;
                for (ActiveBattlePokemon abp : actor.getActivePokemon()) {
                    BattlePokemon bp = abp.getBattlePokemon();
                    if (bp != null) {
                        Pokemon ep = bp.getEffectedPokemon();
                        foes.add((ep.getShiny() ? "★" : "") + CobbleHelpers.speciesDisplay(ep)
                            + " Lv" + ep.getLevel() + " HP" + bp.getHealth() + "/" + bp.getMaxHealth());
                    }
                }
            }
            bm.put("foes", foes);
            snap.put("battle", bm);
        } else {
            snap.put("battle", Map.of("in_battle", false));
        }

        // Nearby wild Pokémon (top 12) + Shiny/Legendary proactive alert!
        List<PokemonEntity> nearby = CobbleHelpers.findNearbyPokemon(her, 48.0);
        List<Map<String, Object>> wildList = new ArrayList<>();
        for (PokemonEntity pe : nearby) {
            Pokemon wp = pe.getPokemon();
            if (!wp.isWild()) continue;
            class_243 ep = pe.method_19538();
            double dist = Math.round(ep.method_1022(pos) * 10.0) / 10.0;
            boolean isRare = wp.getShiny() || wp.isLegendary() || wp.isMythical() || wp.isUltraBeast();
            if (wildList.size() < 12) {
                Map<String, Object> wm = new LinkedHashMap<>();
                wm.put("entity_id", pe.method_5628());
                wm.put("species", wp.getSpecies().getName());
                wm.put("display_name", CobbleHelpers.speciesDisplay(wp));
                wm.put("level", wp.getLevel());
                wm.put("shiny", wp.getShiny());
                wm.put("legendary", wp.isLegendary() || wp.isMythical() || wp.isUltraBeast());
                wm.put("distance", dist);
                wm.put("x", (int) Math.floor(ep.field_1352));
                wm.put("y", (int) Math.floor(ep.field_1351));
                wm.put("z", (int) Math.floor(ep.field_1350));
                wildList.add(wm);
            }
            if (isRare && ALERTED_SHINY_ENTITIES.add(pe.method_5667())) {
                String tag = wp.getShiny() ? "闪光(Shiny)" : "传说(Legendary)";
                // Wake XiaoXi inside MC too!
                NumenApi api = XiaoXiCobbleNumenMod.numen();
                if (api != null) {
                    api.emit(
                        her,
                        "cobble_alert",
                        Map.of("kind", wp.getShiny() ? "shiny" : "legendary", "entity_id", String.valueOf(pe.method_5628())),
                        "附近发现野生" + tag + "宝可梦：" + CobbleHelpers.speciesDisplay(wp) + " Lv" + wp.getLevel()
                            + "（entity_id=" + pe.method_5628() + "，距离 " + dist + " 格，坐标 "
                            + (int) Math.floor(ep.field_1352) + "," + (int) Math.floor(ep.field_1351) + "," + (int) Math.floor(ep.field_1350)
                            + "）！请评估是否用好球尝试收服！",
                        true
                    );
                }
                // And alert QQ bridge!
                Map<String, Object> ev = new LinkedHashMap<>();
                ev.put("type", wp.getShiny() ? "shiny_spotted" : "legendary_spotted");
                ev.put("species", wp.getSpecies().getName());
                ev.put("display_name", CobbleHelpers.speciesDisplay(wp));
                ev.put("level", wp.getLevel());
                ev.put("distance", dist);
                ev.put("x", (int) Math.floor(ep.field_1352));
                ev.put("y", (int) Math.floor(ep.field_1351));
                ev.put("z", (int) Math.floor(ep.field_1350));
                postEventAsync(ev);
            }
        }
        snap.put("nearby_wild", wildList);

        final String json = GSON.toJson(snap);
        IO_EXEC.submit(() -> {
            try {
                Files.createDirectories(MEMORY_DIR);
                Files.writeString(SNAPSHOT_TMP, json, StandardCharsets.UTF_8);
                Files.move(SNAPSHOT_TMP, SNAPSHOT_PATH, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
            } catch (Throwable t) {
                try {
                    Files.writeString(SNAPSHOT_PATH, json, StandardCharsets.UTF_8);
                } catch (Throwable ignored) {}
            }
        });
    }

    public static NumenPlayer findPrimaryCompanionPublic(MinecraftServer server) {
        return findPrimaryCompanion(server);
    }

    public static void postBridgeEvent(String kind, String message, boolean urgent) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("kind", kind);
        ev.put("type", kind);
        ev.put("message", message);
        ev.put("text", message);
        ev.put("urgent", urgent);
        postEventAsync(ev);
    }

    public static void postEventAsync(Map<String, Object> payload) {
        final String body = GSON.toJson(payload);
        IO_EXEC.submit(() -> {
            try {
                HttpRequest req = HttpRequest.newBuilder()
                    .uri(URI.create(BRIDGE_EVENT_URL))
                    .timeout(Duration.ofSeconds(4))
                    .header("Content-Type", "application/json; charset=utf-8")
                    .POST(HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8))
                    .build();
                HTTP.send(req, HttpResponse.BodyHandlers.discarding());
            } catch (Throwable ignored) {}
        });
    }
}
