package com.xiaoxi.cobblenumen;

import com.cobblemon.mod.common.Cobblemon;
import com.cobblemon.mod.common.CobblemonEntities;
import com.cobblemon.mod.common.api.battles.model.PokemonBattle;
import com.cobblemon.mod.common.api.battles.model.actor.BattleActor;
import com.cobblemon.mod.common.api.moves.Move;
import com.cobblemon.mod.common.api.pokemon.evolution.Evolution;
import com.cobblemon.mod.common.api.storage.party.PlayerPartyStore;
import com.cobblemon.mod.common.api.types.ElementalType;
import com.cobblemon.mod.common.battles.ActiveBattlePokemon;
import com.cobblemon.mod.common.battles.BattleRegistry;
import com.cobblemon.mod.common.battles.pokemon.BattlePokemon;
import com.cobblemon.mod.common.block.entity.HealingMachineBlockEntity;
import com.cobblemon.mod.common.entity.pokeball.EmptyPokeBallEntity;
import com.cobblemon.mod.common.entity.pokemon.PokemonEntity;
import com.cobblemon.mod.common.item.PokeBallItem;
import com.cobblemon.mod.common.pokeball.PokeBall;
import com.cobblemon.mod.common.pokemon.Pokemon;
import com.dwinovo.numen.entity.NumenPlayer;
import net.minecraft.class_1297;
import net.minecraft.class_1661;
import net.minecraft.class_1792;
import net.minecraft.class_1799;
import net.minecraft.class_1928;
import net.minecraft.class_1937;
import net.minecraft.class_2244;
import net.minecraft.class_2248;
import net.minecraft.class_2338;
import net.minecraft.class_238;
import net.minecraft.class_239;
import net.minecraft.class_243;
import net.minecraft.class_2586;
import net.minecraft.class_2680;
import net.minecraft.class_2742;
import net.minecraft.class_2960;
import net.minecraft.class_3218;
import net.minecraft.class_3222;
import net.minecraft.class_3965;
import net.minecraft.class_7923;
import net.minecraft.server.MinecraftServer;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

public final class CobbleHelpers {
    private static final List<String> AUTO_BALL_PRIORITY = List.of(
        "cobblemon:ultra_ball",
        "cobblemon:great_ball",
        "cobblemon:quick_ball",
        "cobblemon:dusk_ball",
        "cobblemon:repeat_ball",
        "cobblemon:timer_ball",
        "cobblemon:net_ball",
        "cobblemon:dive_ball",
        "cobblemon:luxury_ball",
        "cobblemon:premier_ball",
        "cobblemon:heal_ball",
        "cobblemon:nest_ball",
        "cobblemon:poke_ball"
    );

    private CobbleHelpers() {}

    public static String itemIdOf(class_1792 item) {
        if (item == null) return "";
        class_2960 id = class_7923.field_41178.method_10221(item);
        return id == null ? "" : id.toString();
    }

    public static String stackIdOf(class_1799 stack) {
        if (stack == null || stack.method_7960()) return "";
        return itemIdOf(stack.method_7909());
    }

    public static class_1792 resolveItem(String query) {
        if (query == null || query.isBlank()) return null;
        String q = query.trim().toLowerCase(Locale.ROOT);
        // 1. Direct id parse
        class_2960 direct = class_2960.method_12829(q);
        if (direct != null && class_7923.field_41178.method_10250(direct)) {
            return class_7923.field_41178.method_10223(direct);
        }
        // 2. Try cobblemon:<q> then minecraft:<q>
        if (!q.contains(":")) {
            class_2960 cob = class_2960.method_12829("cobblemon:" + q);
            if (cob != null && class_7923.field_41178.method_10250(cob)) {
                return class_7923.field_41178.method_10223(cob);
            }
            class_2960 mc = class_2960.method_12829("minecraft:" + q);
            if (mc != null && class_7923.field_41178.method_10250(mc)) {
                return class_7923.field_41178.method_10223(mc);
            }
        }
        // 3. Suffix / path match across all registered items (supports 230+ modpack addons!)
        for (class_2960 id : class_7923.field_41178.method_10235()) {
            String full = id.toString().toLowerCase(Locale.ROOT);
            String path = id.method_12832().toLowerCase(Locale.ROOT);
            if (path.equals(q) || full.endsWith(":" + q) || full.contains(q)) {
                return class_7923.field_41178.method_10223(id);
            }
        }
        return null;
    }

    /** Find inventory slot matching exact/partial item id or display name. Returns -1 if not found. */
    public static int findInventorySlot(class_3222 player, String query) {
        if (player == null || query == null || query.isBlank()) return -1;
        String q = query.trim().toLowerCase(Locale.ROOT);
        class_1661 inv = player.method_31548();
        int size = inv.method_5439();
        int partial = -1;
        for (int i = 0; i < size; i++) {
            class_1799 st = inv.method_5438(i);
            if (st == null || st.method_7960()) continue;
            String id = stackIdOf(st).toLowerCase(Locale.ROOT);
            String path = id.contains(":") ? id.substring(id.indexOf(':') + 1) : id;
            String name = st.method_7964().getString().toLowerCase(Locale.ROOT);
            if (id.equals(q) || path.equals(q) || id.equals("cobblemon:" + q)) {
                return i;
            }
            if (partial < 0 && (id.contains(q) || name.contains(q))) {
                partial = i;
            }
        }
        return partial;
    }

    /** Find best non-Master-Ball Pokéball slot in inventory if ballQuery is omitted. */
    public static int findBestPokeBallSlot(class_3222 player, String ballQuery) {
        if (ballQuery != null && !ballQuery.isBlank()) {
            int idx = findInventorySlot(player, ballQuery);
            if (idx >= 0) {
                class_1799 st = player.method_31548().method_5438(idx);
                if (st.method_7909() instanceof PokeBallItem) return idx;
            }
            return -1;
        }
        class_1661 inv = player.method_31548();
        int size = inv.method_5439();
        // Priority order first (never auto-pick master_ball!)
        for (String pref : AUTO_BALL_PRIORITY) {
            for (int i = 0; i < size; i++) {
                class_1799 st = inv.method_5438(i);
                if (st == null || st.method_7960()) continue;
                if (st.method_7909() instanceof PokeBallItem && stackIdOf(st).equals(pref)) {
                    return i;
                }
            }
        }
        // Any other PokeBallItem except master_ball
        for (int i = 0; i < size; i++) {
            class_1799 st = inv.method_5438(i);
            if (st == null || st.method_7960()) continue;
            if (st.method_7909() instanceof PokeBallItem) {
                String id = stackIdOf(st).toLowerCase(Locale.ROOT);
                if (!id.contains("master_ball") && !id.contains("origin_ball")) {
                    return i;
                }
            }
        }
        return -1;
    }

    public static Map<String, Integer> summarizeCobbleInventory(class_3222 player) {
        Map<String, Integer> map = new LinkedHashMap<>();
        if (player == null) return map;
        class_1661 inv = player.method_31548();
        int size = inv.method_5439();
        for (int i = 0; i < size; i++) {
            class_1799 st = inv.method_5438(i);
            if (st == null || st.method_7960()) continue;
            String id = stackIdOf(st);
            if (id.isEmpty()) continue;
            boolean interesting = id.startsWith("cobblemon:")
                || id.contains("ball")
                || id.contains("candy")
                || id.contains("stone")
                || id.contains("potion")
                || id.contains("revive")
                || id.contains("apricorn")
                || id.contains("mega")
                || id.contains("compass")
                || id.contains("cookie")
                || id.contains("repel")
                || id.contains("mint")
                || id.contains("relic")
                || id.contains("monument");
            if (interesting) {
                map.merge(id, st.method_7947(), Integer::sum);
            }
        }
        return map;
    }

    public static int countPokeBalls(class_3222 player) {
        if (player == null) return 0;
        int total = 0;
        class_1661 inv = player.method_31548();
        int size = inv.method_5439();
        for (int i = 0; i < size; i++) {
            class_1799 st = inv.method_5438(i);
            if (st != null && !st.method_7960() && st.method_7909() instanceof PokeBallItem) {
                total += st.method_7947();
            }
        }
        return total;
    }

    public static List<String> typesOf(Pokemon p) {
        List<String> out = new ArrayList<>();
        if (p == null) return out;
        for (ElementalType t : p.getTypes()) {
            if (t != null) out.add(t.getName());
        }
        return out;
    }

    public static boolean hasPendingEvolution(Pokemon p) {
        if (p == null) return false;
        try {
            return !p.getEvolutionProxy().server().isEmpty();
        } catch (Throwable ignored) {
            return false;
        }
    }

    public static String speciesDisplay(Pokemon p) {
        if (p == null) return "unknown";
        try {
            String cn = p.getDisplayName(false).getString();
            String en = p.getSpecies().getName();
            if (cn != null && !cn.isBlank() && !cn.equalsIgnoreCase(en)) {
                return cn + "(" + en + ")";
            }
            return en;
        } catch (Throwable ignored) {
            return p.getSpecies() != null ? p.getSpecies().getName() : "unknown";
        }
    }

    public static List<PokemonEntity> findNearbyPokemon(class_3222 player, double radius) {
        if (player == null) return List.of();
        class_1937 w = player.method_37908();
        class_243 pos = player.method_19538();
        class_238 box = new class_238(
            pos.field_1352 - radius, pos.field_1351 - Math.min(radius, 32.0), pos.field_1350 - radius,
            pos.field_1352 + radius, pos.field_1351 + Math.min(radius, 32.0), pos.field_1350 + radius
        );
        List<PokemonEntity> list = w.method_8390(PokemonEntity.class, box, e -> e != null && e.method_5805());
        list.sort(Comparator
            .comparing((PokemonEntity e) -> !(e.getPokemon().getShiny() || e.getPokemon().isLegendary() || e.getPokemon().isMythical()))
            .thenComparingDouble(e -> e.method_19538().method_1022(pos))
        );
        return list;
    }

    public static HealingMachineBlockEntity findNearestHealingMachine(class_3222 player, int radius) {
        if (player == null) return null;
        class_1937 world = player.method_37908();
        class_2338 origin = player.method_24515();
        HealingMachineBlockEntity best = null;
        double bestDistSq = Double.MAX_VALUE;
        int ox = origin.method_10263();
        int oy = origin.method_10264();
        int oz = origin.method_10260();
        for (int dx = -radius; dx <= radius; dx++) {
            for (int dy = -4; dy <= 4; dy++) {
                for (int dz = -radius; dz <= radius; dz++) {
                    class_2338 bp = new class_2338(ox + dx, oy + dy, oz + dz);
                    class_2586 be = world.method_8321(bp);
                    if (be instanceof HealingMachineBlockEntity hm) {
                        double dsq = dx * dx + dy * dy + dz * dz;
                        if (dsq < bestDistSq) {
                            bestDistSq = dsq;
                            best = hm;
                        }
                    }
                }
            }
        }
        return best;
    }

    /** Spawn a real aimed EmptyPokeBallEntity towards targetEntity and consume 1 ball from inventory. */
    public static boolean throwAimedPokeBall(class_3222 player, PokemonEntity target, int invSlot) {
        class_1661 inv = player.method_31548();
        class_1799 stack = inv.method_5438(invSlot);
        if (stack == null || stack.method_7960() || !(stack.method_7909() instanceof PokeBallItem pbItem)) {
            return false;
        }
        PokeBall pokeBall = pbItem.getPokeBall();
        class_1937 world = player.method_37908();
        EmptyPokeBallEntity ballEntity = new EmptyPokeBallEntity(pokeBall, world, player, CobblemonEntities.EMPTY_POKEBALL);

        class_243 eye = player.method_33571();
        class_243 targetCenter = target.method_19538().method_1019(new class_243(0.0, Math.max(0.4, target.method_17682() * 0.5), 0.0));
        class_243 diff = targetCenter.method_1020(eye);
        double dist = Math.max(0.5, diff.method_1033());
        // Slight upward gravity arc compensation so ball hits dead center
        double dyComp = diff.field_1351 + Math.min(2.0, dist * 0.045);
        class_243 aimDir = new class_243(diff.field_1352, dyComp, diff.field_1350).method_1029();
        float power = Math.max(1.35f, pokeBall.getThrowPower());

        // Start slightly in front of thrower toward target so it doesn't collide with thrower
        class_243 spawnPos = eye.method_1019(aimDir.method_1021(Math.min(0.9, dist * 0.4)));
        ballEntity.method_33574(spawnPos);
        ballEntity.method_7432(player);
        ballEntity.method_7485(aimDir.field_1352, aimDir.field_1351, aimDir.field_1350, power, 0.25f);

        boolean spawned = world.method_8649(ballEntity);
        if (spawned) {
            stack.method_7934(1);
        }
        return spawned;
    }

    /** Compact dynamic <cobblemon> state injected into XiaoXi's runtime state tail every turn. */
    public static String formatBodyState(NumenPlayer her) {
        if (her == null) return "";
        try {
            PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
            StringBuilder sb = new StringBuilder();
            sb.append("<cobblemon>");
            sb.append("party(").append(party.occupied()).append("/6)=[");
            boolean first = true;
            for (int i = 0; i < 6; i++) {
                Pokemon p = party.get(i);
                if (p == null) continue;
                if (!first) sb.append(", ");
                first = false;
                sb.append("#").append(i + 1).append(" ");
                if (p.getShiny()) sb.append("★");
                sb.append(speciesDisplay(p))
                  .append(" Lv").append(p.getLevel())
                  .append(" HP").append(p.getCurrentHealth()).append("/").append(p.getMaxHealth());
                if (p.getEntity() != null) sb.append("(out)");
                if (hasPendingEvolution(p)) sb.append("(canEvolve!)");
            }
            sb.append("]; pokeballs=").append(countPokeBalls(her));

            PokemonBattle battle = BattleRegistry.getBattleByParticipatingPlayer(her);
            if (battle != null && !battle.getEnded()) {
                BattleActor selfActor = battle.getActor(her);
                sb.append("; IN_BATTLE(turn=").append(battle.getTurn());
                if (selfActor != null) {
                    sb.append(", mustChoose=").append(selfActor.getMustChoose());
                }
                for (BattleActor actor : battle.getActors()) {
                    if (selfActor != null && actor == selfActor) continue;
                    for (ActiveBattlePokemon abp : actor.getActivePokemon()) {
                        BattlePokemon bp = abp.getBattlePokemon();
                        if (bp != null) {
                            Pokemon ep = bp.getEffectedPokemon();
                            sb.append(", foe=").append(ep.getShiny() ? "★" : "")
                              .append(speciesDisplay(ep))
                              .append(" Lv").append(ep.getLevel())
                              .append(" HP").append(bp.getHealth()).append("/").append(bp.getMaxHealth());
                        }
                    }
                }
                sb.append(")");
            }

            // Highlight any nearby Shiny/Legendary wild Pokémon within 40 blocks
            List<PokemonEntity> near = findNearbyPokemon(her, 40.0);
            List<String> special = new ArrayList<>();
            for (PokemonEntity pe : near) {
                Pokemon wp = pe.getPokemon();
                if (!wp.isWild()) continue;
                if (wp.getShiny() || wp.isLegendary() || wp.isMythical() || wp.isUltraBeast()) {
                    int dist = (int) Math.round(pe.method_19538().method_1022(her.method_19538()));
                    special.add((wp.getShiny() ? "★闪光" : "★传说") + speciesDisplay(wp) + " Lv" + wp.getLevel() + " id=" + pe.method_5628() + " " + dist + "m");
                }
            }
            if (!special.isEmpty()) {
                sb.append("; NEARBY_RARE=[").append(String.join(", ", special)).append("]");
            }
            String looked = describeOwnerTarget(her);
            if (!looked.isEmpty()) {
                sb.append("; owner_looking_at=").append(looked);
            }
            if (ModpackApi.hasSmartphone(her)) {
                sb.append("; smartphone=ready(headless_screen,no_battery_needed,use_mod.api.phone_*)");
            }
            sb.append("</cobblemon>");
            return sb.toString();
        } catch (Throwable t) {
            return "";
        }
    }

    public record OwnerLookTarget(
        String kind,
        String label,
        int entityId,
        String blockId,
        int x,
        int y,
        int z,
        double distance
    ) {}

    /** Raycast from the owner's crosshair (entity up to 36 blocks, else block up to 24 blocks) so the owner can point at ANY Pokémon/block naturally just by looking at it! */
    public static OwnerLookTarget raycastOwnerTarget(NumenPlayer her) {
        if (her == null) return null;
        try {
            class_3222 owner = her.resolveOwnerPlayer();
            if (owner == null || owner.method_37908() != her.method_37908()) return null;
            class_1937 world = owner.method_37908();
            class_243 eye = owner.method_33571();
            class_243 look = owner.method_5720();
            double maxEntDist = 36.0;
            class_243 end = eye.method_1019(look.method_1021(maxEntDist));
            class_238 searchBox = new class_238(
                Math.min(eye.field_1352, end.field_1352) - 1.5,
                Math.min(eye.field_1351, end.field_1351) - 1.5,
                Math.min(eye.field_1350, end.field_1350) - 1.5,
                Math.max(eye.field_1352, end.field_1352) + 1.5,
                Math.max(eye.field_1351, end.field_1351) + 1.5,
                Math.max(eye.field_1350, end.field_1350) + 1.5
            );
            List<class_1297> ents = world.method_8333(owner, searchBox, e -> e != null && e != owner && e != her && e.method_5805());
            class_1297 bestEnt = null;
            double bestDist = maxEntDist + 1.0;
            for (class_1297 e : ents) {
                class_238 bb = e.method_5829().method_1014(0.45);
                var hitOpt = bb.method_992(eye, end);
                if (hitOpt.isPresent()) {
                    double d = eye.method_1022(hitOpt.get());
                    if (d < bestDist) {
                        bestDist = d;
                        bestEnt = e;
                    }
                }
            }
            if (bestEnt != null) {
                class_243 ep = bestEnt.method_19538();
                double d1 = Math.round(bestDist * 10.0) / 10.0;
                if (bestEnt instanceof PokemonEntity pe) {
                    Pokemon p = pe.getPokemon();
                    String lbl = (p.isWild() ? "野生" : "训练家")
                        + (p.getShiny() ? "★闪光" : "")
                        + speciesDisplay(p) + " Lv" + p.getLevel();
                    return new OwnerLookTarget("pokemon", lbl, pe.method_5628(), "",
                        (int) Math.floor(ep.field_1352), (int) Math.floor(ep.field_1351), (int) Math.floor(ep.field_1350), d1);
                }
                return new OwnerLookTarget("entity", bestEnt.method_5477().getString(), bestEnt.method_5628(), "",
                    (int) Math.floor(ep.field_1352), (int) Math.floor(ep.field_1351), (int) Math.floor(ep.field_1350), d1);
            }

            class_239 hit = owner.method_5745(24.0, 0.0f, false);
            if (hit instanceof class_3965 bhr && hit.method_17783() == class_239.class_240.field_1332) {
                class_2338 bp = bhr.method_17777();
                class_2680 st = world.method_8320(bp);
                class_2248 blk = st.method_26204();
                class_2960 bid = class_7923.field_41175.method_10221(blk);
                String bidStr = bid == null ? "" : bid.toString();
                if (!bidStr.isEmpty() && !bidStr.equals("minecraft:air")) {
                    double d1 = Math.round(eye.method_1022(hit.method_17784()) * 10.0) / 10.0;
                    String bname = blk.method_9518().getString();
                    return new OwnerLookTarget("block", bname + "(" + bidStr + ")", -1, bidStr,
                        bp.method_10263(), bp.method_10264(), bp.method_10260(), d1);
                }
            }
        } catch (Throwable ignored) {}
        return null;
    }

    public static String describeOwnerTarget(NumenPlayer her) {
        OwnerLookTarget t = raycastOwnerTarget(her);
        if (t == null) return "";
        if ("pokemon".equals(t.kind()) || "entity".equals(t.kind())) {
            return t.label() + " [entity_id=" + t.entityId() + ", pos=(" + t.x() + "," + t.y() + "," + t.z() + "), dist=" + t.distance() + "m]";
        }
        return "方块 " + t.label() + " [pos=(" + t.x() + "," + t.y() + "," + t.z() + "), dist=" + t.distance() + "m]";
    }

    /** Find the nearest unoccupied BedBlock HEAD position around center within radius. */
    public static class_2338 findNearestFreeBedHead(class_1937 world, class_2338 center, int radius) {
        if (world == null || center == null) return null;
        int ox = center.method_10263();
        int oy = center.method_10264();
        int oz = center.method_10260();
        class_2338 best = null;
        double bestDistSq = Double.MAX_VALUE;
        for (int dx = -radius; dx <= radius; dx++) {
            for (int dy = -4; dy <= 4; dy++) {
                for (int dz = -radius; dz <= radius; dz++) {
                    class_2338 bp = new class_2338(ox + dx, oy + dy, oz + dz);
                    class_2680 st = world.method_8320(bp);
                    if (st.method_26204() instanceof class_2244) {
                        try {
                            boolean occupied = Boolean.TRUE.equals(st.method_11654(class_2244.field_9968));
                            class_2742 part = st.method_11654(class_2244.field_9967);
                            if (!occupied && part == class_2742.field_12560) {
                                double dsq = dx * dx + dy * dy + dz * dz;
                                if (dsq < bestDistSq) {
                                    bestDistSq = dsq;
                                    best = bp;
                                }
                            }
                        } catch (Throwable ignored) {}
                    }
                }
            }
        }
        return best;
    }

    /** Ensure playersSleepingPercentage <= 50 in singleplayer so owner is never blocked from skipping night when only 1 bed exists or XiaoXi is far away. */
    public static void ensureFriendlySleepGamerule(MinecraftServer server) {
        if (server == null) return;
        try {
            var ov = server.method_30002();
            if (ov == null) return;
            var rule = ov.method_8450().method_20746(class_1928.field_28357);
            if (rule != null && rule.method_20763() > 50) {
                rule.method_35236(50, server);
                XiaoXiCobbleNumenMod.LOG.info("[xiaoxi_cobblemon_numen] Adjusted playersSleepingPercentage to 50 for seamless co-sleeping.");
            }
        } catch (Throwable ignored) {}
    }

    public static String describeMove(Move m) {
        if (m == null) return "";
        return m.getName() + "(" + m.getType().getName() + ",pow=" + (int) m.getPower() + ",pp=" + m.getCurrentPp() + "/" + m.getMaxPp() + ")";
    }

    public static List<String> pendingEvolutionIds(Pokemon p) {
        List<String> ids = new ArrayList<>();
        if (p == null) return ids;
        try {
            for (Evolution evo : p.getEvolutionProxy().server()) {
                ids.add(evo.getId());
            }
        } catch (Throwable ignored) {}
        return ids;
    }
}
