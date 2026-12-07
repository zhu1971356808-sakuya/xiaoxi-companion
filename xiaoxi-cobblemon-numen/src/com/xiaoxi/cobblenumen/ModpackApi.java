package com.xiaoxi.cobblenumen;

import com.cobblemon.mod.common.Cobblemon;
import com.cobblemon.mod.common.api.pokedex.PokedexEntryProgress;
import com.cobblemon.mod.common.api.pokedex.PokedexManager;
import com.cobblemon.mod.common.api.pokemon.PokemonSpecies;
import com.cobblemon.mod.common.api.storage.party.PlayerPartyStore;
import com.cobblemon.mod.common.api.storage.pc.PCBox;
import com.cobblemon.mod.common.api.storage.pc.PCStore;
import com.cobblemon.mod.common.pokemon.Pokemon;
import com.cobblemon.mod.common.pokemon.Species;
import com.dwinovo.numen.agent.script.ApiError;
import com.dwinovo.numen.agent.script.ErrorKind;
import com.dwinovo.numen.entity.NumenPlayer;
import com.dwinovo.numen.sdk.Fn;
import com.dwinovo.numen.sdk.Positional;
import com.dwinovo.numen.sdk.ServerCall;
import com.mojang.datafixers.util.Pair;
import net.fabricmc.fabric.api.transfer.v1.item.ItemStorage;
import net.fabricmc.fabric.api.transfer.v1.item.ItemVariant;
import net.fabricmc.fabric.api.transfer.v1.storage.Storage;
import net.fabricmc.fabric.api.transfer.v1.storage.StorageView;
import net.fabricmc.fabric.api.transfer.v1.transaction.Transaction;
import net.minecraft.class_1268;
import net.minecraft.class_1269;
import net.minecraft.class_1297;
import net.minecraft.class_1661;
import net.minecraft.class_1703;
import net.minecraft.class_1713;
import net.minecraft.class_1730;
import net.minecraft.class_1735;
import net.minecraft.class_1792;
import net.minecraft.class_1799;
import net.minecraft.class_1856;
import net.minecraft.class_1860;
import net.minecraft.class_1959;
import net.minecraft.class_2248;
import net.minecraft.class_2338;
import net.minecraft.class_2350;
import net.minecraft.class_2378;
import net.minecraft.class_243;
import net.minecraft.class_2561;
import net.minecraft.class_2586;
import net.minecraft.class_2680;
import net.minecraft.class_2960;
import net.minecraft.class_3195;
import net.minecraft.class_3218;
import net.minecraft.class_3222;
import net.minecraft.class_3956;
import net.minecraft.class_3965;
import net.minecraft.class_4208;
import net.minecraft.class_5321;
import net.minecraft.class_6880;
import net.minecraft.class_6885;
import net.minecraft.class_7923;
import net.minecraft.class_7924;
import net.minecraft.class_8786;
import net.minecraft.class_9331;
import net.minecraft.server.MinecraftServer;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.math.BigInteger;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.stream.Stream;

/**
 * Full-modpack server-side Lua API (mod.api.*):
 * - Refined Storage 2.0.9 direct network grid/storage list, deposit, withdraw
 * - Universal Fabric Transfer API (Sophisticated Storage, Backpacks, Lootr, drawers, chests)
 * - Server-side Vein Mining / Bulk Dismantle (real tool durability + drops)
 * - Unrestricted modded block / item / entity right-click & custom ScreenHandler GUI control
 * - Runtime 233-mod item, block, mod-list, and recipe encyclopedia search
 */
public final class ModpackApi {
    private ModpackApi() {}

    // ---------------- DTOs ----------------

    public record ItemEntry(String id, String name, long amount) {}

    public record RsListArgs(Optional<String> query, Optional<Integer> radius) {}
    public record RsListResult(boolean found, String block, int x, int y, int z, long totalStored, int matched, List<ItemEntry> items) {}

    public record RsDepositArgs(Optional<String> item, Optional<Integer> count, Optional<Integer> radius) {}
    public record RsDepositResult(boolean ok, long deposited, String message) {}

    public record RsWithdrawArgs(String item, Optional<Integer> count, Optional<Integer> radius) {}
    public record RsWithdrawResult(boolean ok, long withdrawn, String itemId, String itemName, String message) {}

    public record StorageListArgs(Optional<Integer> x, Optional<Integer> y, Optional<Integer> z, Optional<String> query) {}
    public record StorageListResult(boolean found, String block, int x, int y, int z, List<ItemEntry> items) {}

    public record StorageDepositArgs(int x, int y, int z, Optional<String> item, Optional<Integer> count) {}
    public record StorageWithdrawArgs(int x, int y, int z, String item, Optional<Integer> count) {}

    public record VeinMineArgs(int x, int y, int z, Optional<Integer> maxBlocks) {}
    public record VeinMineResult(boolean ok, String blockId, int mined, String message) {}

    public record UseBlockArgs(int x, int y, int z, Optional<String> item, Optional<Boolean> sneak, Optional<String> side) {}
    public record UseItemArgs(Optional<String> item, Optional<Boolean> sneak) {}
    public record UseEntityArgs(int entityId, Optional<String> item, Optional<Boolean> sneak) {}
    public record UseResult(boolean ok, String actionResult, boolean guiOpened, String guiClass, String message) {}

    public record GuiSlotEntry(int slot, String id, String name, int count) {}
    public record GuiListResult(boolean open, String menuClass, int totalSlots, List<GuiSlotEntry> items) {}
    public record GuiClickArgs(int slot, Optional<Integer> button, Optional<Boolean> quickMove) {}

    public record SearchItemsArgs(String query, Optional<String> modId, Optional<Integer> limit) {}
    public record SearchItemEntry(String id, String name, boolean isBlock) {}
    public record SearchItemsResult(int count, List<SearchItemEntry> items) {}

    public record RecipeArgs(String item, Optional<Integer> limit) {}
    public record RecipeEntry(String id, String outputId, String outputName, int outputCount, List<String> ingredients) {}
    public record RecipeResult(int count, List<RecipeEntry> recipes) {}

    public record ModListArgs(@Positional Optional<String> query) {}
    public record ModEntry(String modId, int itemCount) {}
    public record ModListResult(int totalMods, List<ModEntry> mods) {}

    public record ActionResult(boolean ok, String message) {}

    public record PhoneStatusResult(
        boolean hasPhone,
        String itemId,
        int slot,
        boolean energyEnabled,
        int energy,
        int maxEnergy,
        String cobbledollars,
        boolean rsLinked,
        String rsDimension,
        int rsX,
        int rsY,
        int rsZ,
        List<String> upgrades,
        String message
    ) {}
    public record PhoneActionArgs(String action) {}
    public record PhoneActionResult(boolean ok, String action, boolean guiOpened, String guiClass, String screenText, String message) {}
    public record PhoneEnderListArgs(@Positional Optional<String> query) {}
    public record PhoneEnderDepositArgs(Optional<String> item, Optional<Integer> count) {}
    public record PhoneEnderWithdrawArgs(String item, Optional<Integer> count) {}
    public record PhoneCraftArgs(String item, Optional<Integer> count) {}
    public record PhoneCraftResult(boolean ok, String craftedId, String craftedName, int craftedCount, String message) {}
    public record ShopOfferEntry(String category, String itemId, String name, String price) {}
    public record PhoneShopArgs(@Positional Optional<String> query) {}
    public record PhoneShopResult(boolean ok, String balance, int totalOffers, List<ShopOfferEntry> offers, List<ShopOfferEntry> bankOffers, String message) {}
    public record PhoneBuyArgs(String item, Optional<Integer> count) {}
    public record PhoneSellArgs(Optional<String> item, Optional<Integer> count) {}
    public record PhoneTradeResult(boolean ok, String itemId, String itemName, int count, String totalPrice, String balanceAfter, String message) {}
    public record WaystoneEntry(String name, String dimension, int x, int y, int z, int distance) {}
    public record PhoneWaystonesResult(boolean ok, int count, List<WaystoneEntry> waystones, String message) {}
    public record PhoneWarpArgs(String name) {}
    public record PhonePokeInfoArgs(String query) {}
    public record PhonePokeInfoResult(boolean ok, int dexNumber, String name, String types, String baseStats, List<String> abilities, List<String> evolutions, List<String> spawnBiomes, String message) {}
    public record PhoneLocateArgs(String kind, String query) {}
    public record PhoneLocateResult(boolean ok, String kind, String matchedId, String matchedName, int x, int y, int z, int distance, String message) {}
    public record EmoteArgs(String action, Optional<Integer> seconds) {}
    public record YsmAnimsResult(int count, List<String> animations) {}

    // ---------------- Refined Storage 2.0.9 Reflection Bridge ----------------

    private record RsHandle(Object rootStorage, class_2338 pos, String blockId) {}

    private static Class<?> loadClassSafe(String name) {
        try {
            return Class.forName(name);
        } catch (Throwable t) {
            return null;
        }
    }

    private static Field findFieldInHierarchy(Class<?> cls, String name) {
        Class<?> cur = cls;
        while (cur != null && cur != Object.class) {
            try {
                Field f = cur.getDeclaredField(name);
                f.setAccessible(true);
                return f;
            } catch (NoSuchFieldException ignored) {
                cur = cur.getSuperclass();
            }
        }
        return null;
    }

    private static RsHandle extractRsHandleFromBlockEntity(class_3218 lvl, class_2338 pos, String prefix) {
        Class<?> baseBeCls = loadClassSafe("com.refinedmods.refinedstorage.common.api.support.network.AbstractNetworkNodeContainerBlockEntity");
        Class<?> storageCompCls = loadClassSafe("com.refinedmods.refinedstorage.api.network.storage.StorageNetworkComponent");
        if (baseBeCls == null || storageCompCls == null || lvl == null || pos == null) return null;
        try {
            class_2586 be = lvl.method_8321(pos);
            if (be == null || !baseBeCls.isInstance(be)) return null;
            Field fNode = findFieldInHierarchy(be.getClass(), "mainNetworkNode");
            if (fNode == null) return null;
            Object node = fNode.get(be);
            if (node == null) return null;
            Method mGetNet = node.getClass().getMethod("getNetwork");
            Object net = mGetNet.invoke(node);
            if (net == null) return null;
            Method mGetComp = net.getClass().getMethod("getComponent", Class.class);
            Object comp = mGetComp.invoke(net, storageCompCls);
            if (comp != null) {
                class_2680 st = lvl.method_8320(pos);
                class_2960 bid = class_7923.field_41175.method_10221(st.method_26204());
                String idStr = bid == null ? "refinedstorage:node" : bid.toString();
                return new RsHandle(comp, pos, prefix.isEmpty() ? idStr : (prefix + idStr));
            }
        } catch (Throwable ignored) {}
        return null;
    }

    @SuppressWarnings("unchecked")
    private static class_4208 readRsNetworkLocation(class_1799 stack) {
        if (stack == null || stack.method_7960()) return null;
        try {
            Class<?> dcCls = loadClassSafe("com.refinedmods.refinedstorage.common.content.DataComponents");
            if (dcCls == null) return null;
            Object inst = dcCls.getField("INSTANCE").get(null);
            Object compType = dcCls.getMethod("getNetworkLocation").invoke(inst);
            if (compType instanceof class_9331<?> ct) {
                Object val = stack.method_57824((class_9331<Object>) ct);
                if (val instanceof class_4208 gp) return gp;
            }
        } catch (Throwable ignored) {}
        return null;
    }

    private static RsHandle findSmartphoneRsStorage(NumenPlayer her) {
        MinecraftServer server = her.method_5682();
        if (server == null) return null;
        class_1661 inv = her.method_31548();
        for (int i = 0; i < inv.method_5439(); i++) {
            class_1799 st = inv.method_5438(i);
            if (st == null || st.method_7960()) continue;
            class_4208 loc = readRsNetworkLocation(st);
            if (loc == null) continue;
            class_3218 dim = server.method_3847(loc.comp_2207());
            if (dim == null) continue;
            RsHandle h = extractRsHandleFromBlockEntity(dim, loc.comp_2208(), "smartphone:");
            if (h != null) return h;
        }
        return null;
    }

    private static RsHandle findNearestRsStorage(NumenPlayer her, int radius) {
        Class<?> baseBeCls = loadClassSafe("com.refinedmods.refinedstorage.common.api.support.network.AbstractNetworkNodeContainerBlockEntity");
        Class<?> storageCompCls = loadClassSafe("com.refinedmods.refinedstorage.api.network.storage.StorageNetworkComponent");
        if (baseBeCls == null || storageCompCls == null) return null;

        class_3218 lvl = her.method_51469();
        class_2338 origin = her.method_24515();
        int r = Math.max(2, Math.min(24, radius));
        RsHandle best = null;
        double bestDistSq = Double.MAX_VALUE;

        for (int dx = -r; dx <= r; dx++) {
            for (int dy = -6; dy <= 6; dy++) {
                for (int dz = -r; dz <= r; dz++) {
                    class_2338 p = origin.method_10069(dx, dy, dz);
                    class_2586 be = lvl.method_8321(p);
                    if (be == null || !baseBeCls.isInstance(be)) continue;
                    double d2 = dx * dx + dy * dy + dz * dz;
                    if (d2 >= bestDistSq) continue;
                    RsHandle cand = extractRsHandleFromBlockEntity(lvl, p, "");
                    if (cand != null) {
                        best = cand;
                        bestDistSq = d2;
                    }
                }
            }
        }
        if (best != null) return best;
        // Wireless fallback: if carrying a Smartphone (or Wireless Grid) linked to an RS network, access it from ANYWHERE!
        return findSmartphoneRsStorage(her);
    }

    private static boolean isProtectedKeepItem(String itemId) {
        String low = itemId.toLowerCase(Locale.ROOT);
        return low.contains("ball")
            || low.contains("pickaxe")
            || low.contains("axe")
            || low.contains("shovel")
            || low.contains("sword")
            || low.contains("hoe")
            || low.contains("wand")
            || low.contains("compass")
            || low.contains("smartphone")
            || low.contains("pokenav")
            || low.contains("backpack")
            || low.contains("bread")
            || low.contains("cooked_")
            || low.contains("apple")
            || low.contains("torch");
    }

    @Fn("List items stored in the nearest Refined Storage 2.0 network (Grid/Terminal/Controller). Optional query filters by item ID or Chinese name.")
    public static RsListResult rs_list(ServerCall call, RsListArgs args) {
        NumenPlayer her = call.her();
        int radius = args.radius().orElse(14);
        RsHandle h = findNearestRsStorage(her, radius);
        if (h == null) {
            return new RsListResult(false, "", 0, 0, 0, 0, 0, List.of());
        }
        String q = args.query().orElse("").trim().toLowerCase(Locale.ROOT);
        List<ItemEntry> out = new ArrayList<>();
        long total = 0;
        try {
            Class<?> itemResCls = loadClassSafe("com.refinedmods.refinedstorage.common.support.resource.ItemResource");
            Method mGetAll = h.rootStorage().getClass().getMethod("getAll");
            Method mGetStored = h.rootStorage().getClass().getMethod("getStored");
            total = ((Number) mGetStored.invoke(h.rootStorage())).longValue();
            Collection<?> all = (Collection<?>) mGetAll.invoke(h.rootStorage());
            for (Object ra : all) {
                Object res = ra.getClass().getMethod("resource").invoke(ra);
                long amt = ((Number) ra.getClass().getMethod("amount").invoke(ra)).longValue();
                if (amt <= 0 || itemResCls == null || !itemResCls.isInstance(res)) continue;
                class_1799 st = (class_1799) itemResCls.getMethod("toItemStack").invoke(res);
                String id = CobbleHelpers.stackIdOf(st);
                String name = st.method_7964().getString();
                if (!q.isEmpty() && !id.toLowerCase(Locale.ROOT).contains(q) && !name.toLowerCase(Locale.ROOT).contains(q)) {
                    continue;
                }
                out.add(new ItemEntry(id, name, amt));
            }
            out.sort(Comparator.comparingLong(ItemEntry::amount).reversed());
            int matched = out.size();
            if (out.size() > 60) out = new ArrayList<>(out.subList(0, 60));
            return new RsListResult(
                true, h.blockId(),
                h.pos().method_10263(), h.pos().method_10264(), h.pos().method_10260(),
                total, matched, out
            );
        } catch (Throwable t) {
            throw new ApiError(ErrorKind.FAILED, "mod_error", "Refined Storage list failed: " + t.getMessage());
        }
    }

    @Fn("Deposit items from your inventory directly into the nearest Refined Storage 2.0 network (Grid/Terminal). Pass item='all' to deposit all non-tool/non-ball blocks & materials, or pass a specific item ID / Chinese name like 'cherry_planks' or '樱花木板'.")
    public static RsDepositResult rs_deposit(ServerCall call, RsDepositArgs args) {
        NumenPlayer her = call.her();
        int radius = args.radius().orElse(14);
        RsHandle h = findNearestRsStorage(her, radius);
        if (h == null) {
            return new RsDepositResult(false, 0, "附近 " + radius + " 格内没找到已通电的精致存储 (Refined Storage) 终端或网络节点。");
        }
        String query = args.item().orElse("all").trim().toLowerCase(Locale.ROOT);
        boolean depositAll = query.isEmpty() || query.equals("all") || query.equals("*");
        int remainingLimit = args.count().orElse(Integer.MAX_VALUE);
        if (remainingLimit <= 0) remainingLimit = Integer.MAX_VALUE;

        try {
            Class<?> itemResCls = loadClassSafe("com.refinedmods.refinedstorage.common.support.resource.ItemResource");
            Class<?> resKeyCls = loadClassSafe("com.refinedmods.refinedstorage.api.resource.ResourceKey");
            Class<?> actionCls = loadClassSafe("com.refinedmods.refinedstorage.api.core.Action");
            Class<?> actorCls = loadClassSafe("com.refinedmods.refinedstorage.api.storage.Actor");
            Method mOfStack = itemResCls.getMethod("ofItemStack", class_1799.class);
            Object actionExec = Enum.valueOf((Class<Enum>) actionCls, "EXECUTE");
            Object actorEmpty = actorCls.getField("EMPTY").get(null);
            Method mInsert = h.rootStorage().getClass().getMethod("insert", resKeyCls, long.class, actionCls, actorCls);

            class_1661 inv = her.method_31548();
            long totalDeposited = 0;
            int stacksMoved = 0;
            for (int i = 0; i < 36 && remainingLimit > 0; i++) {
                class_1799 st = inv.method_5438(i);
                if (st == null || st.method_7960()) continue;
                String id = CobbleHelpers.stackIdOf(st);
                String name = st.method_7964().getString();
                if (depositAll) {
                    if (isProtectedKeepItem(id)) continue;
                } else {
                    if (!id.toLowerCase(Locale.ROOT).contains(query) && !name.toLowerCase(Locale.ROOT).contains(query)) {
                        continue;
                    }
                }
                int want = Math.min(st.method_7947(), remainingLimit);
                Object resKey = mOfStack.invoke(null, st);
                long inserted = ((Number) mInsert.invoke(h.rootStorage(), resKey, (long) want, actionExec, actorEmpty)).longValue();
                if (inserted > 0) {
                    st.method_7934((int) inserted);
                    if (st.method_7960()) inv.method_5447(i, class_1799.field_8037);
                    totalDeposited += inserted;
                    remainingLimit -= (int) inserted;
                    stacksMoved++;
                }
            }
            if (totalDeposited == 0) {
                return new RsDepositResult(false, 0, "没有可存入终端的匹配物品（或存储磁盘已满）。");
            }
            return new RsDepositResult(true, totalDeposited, "已把 " + totalDeposited + " 个物品（" + stacksMoved + " 组）直接存入精致存储终端 (" + h.pos().method_10263() + "," + h.pos().method_10264() + "," + h.pos().method_10260() + ")。");
        } catch (Throwable t) {
            throw new ApiError(ErrorKind.FAILED, "mod_error", "Refined Storage deposit failed: " + t.getMessage());
        }
    }

    @Fn("Withdraw items from the nearest Refined Storage 2.0 network (Grid/Terminal) into your inventory by item ID or Chinese name.")
    public static RsWithdrawResult rs_withdraw(ServerCall call, RsWithdrawArgs args) {
        NumenPlayer her = call.her();
        int radius = args.radius().orElse(14);
        RsHandle h = findNearestRsStorage(her, radius);
        if (h == null) {
            return new RsWithdrawResult(false, 0, "", "", "附近 " + radius + " 格内没找到已通电的精致存储终端。");
        }
        String q = args.item() == null ? "" : args.item().trim().toLowerCase(Locale.ROOT);
        if (q.isEmpty()) throw new ApiError(ErrorKind.BAD_ARGUMENT, "item is required", "Pass an item ID or Chinese name");
        int wantCount = Math.max(1, Math.min(576, args.count().orElse(64)));

        try {
            Class<?> itemResCls = loadClassSafe("com.refinedmods.refinedstorage.common.support.resource.ItemResource");
            Class<?> resKeyCls = loadClassSafe("com.refinedmods.refinedstorage.api.resource.ResourceKey");
            Class<?> actionCls = loadClassSafe("com.refinedmods.refinedstorage.api.core.Action");
            Class<?> actorCls = loadClassSafe("com.refinedmods.refinedstorage.api.storage.Actor");
            Object actionExec = Enum.valueOf((Class<Enum>) actionCls, "EXECUTE");
            Object actorEmpty = actorCls.getField("EMPTY").get(null);
            Method mGetAll = h.rootStorage().getClass().getMethod("getAll");
            Method mExtract = h.rootStorage().getClass().getMethod("extract", resKeyCls, long.class, actionCls, actorCls);
            Method mInsert = h.rootStorage().getClass().getMethod("insert", resKeyCls, long.class, actionCls, actorCls);

            Object matchedRes = null;
            String matchedId = "";
            String matchedName = "";
            long available = 0;

            Collection<?> all = (Collection<?>) mGetAll.invoke(h.rootStorage());
            for (Object ra : all) {
                Object res = ra.getClass().getMethod("resource").invoke(ra);
                long amt = ((Number) ra.getClass().getMethod("amount").invoke(ra)).longValue();
                if (amt <= 0 || !itemResCls.isInstance(res)) continue;
                class_1799 probe = (class_1799) itemResCls.getMethod("toItemStack").invoke(res);
                String id = CobbleHelpers.stackIdOf(probe);
                String idLow = id.toLowerCase(Locale.ROOT);
                String path = idLow.contains(":") ? idLow.substring(idLow.indexOf(':') + 1) : idLow;
                String name = probe.method_7964().getString();
                if (idLow.equals(q) || path.equals(q)) {
                    matchedRes = res;
                    matchedId = id;
                    matchedName = name;
                    available = amt;
                    break;
                }
                if (matchedRes == null && (idLow.contains(q) || name.toLowerCase(Locale.ROOT).contains(q))) {
                    matchedRes = res;
                    matchedId = id;
                    matchedName = name;
                    available = amt;
                }
            }
            if (matchedRes == null) {
                return new RsWithdrawResult(false, 0, "", "", "精致存储里没找到匹配 '" + args.item() + "' 的物品。");
            }
            long toTake = Math.min(wantCount, available);
            long extracted = ((Number) mExtract.invoke(h.rootStorage(), matchedRes, toTake, actionExec, actorEmpty)).longValue();
            if (extracted <= 0) {
                return new RsWithdrawResult(false, 0, matchedId, matchedName, "从精致存储提取失败。");
            }
            class_1799 sample = (class_1799) itemResCls.getMethod("toItemStack").invoke(matchedRes);
            int maxStack = Math.max(1, sample.method_7914());
            long left = extracted;
            long given = 0;
            while (left > 0) {
                int chunk = (int) Math.min(maxStack, left);
                class_1799 piece = sample.method_46651(chunk);
                if (her.method_31548().method_7394(piece)) {
                    given += chunk - piece.method_7947();
                    if (!piece.method_7960()) {
                        // Put ALL remaining uninserted items back into RS so nothing is voided!
                        long uninserted = (left - chunk) + (long) piece.method_7947();
                        if (uninserted > 0) {
                            mInsert.invoke(h.rootStorage(), matchedRes, uninserted, actionExec, actorEmpty);
                        }
                        break;
                    }
                    left -= chunk;
                } else {
                    // Inventory full, return ALL remaining uninserted items to RS!
                    given += chunk - piece.method_7947();
                    long uninserted = (left - chunk) + (long) piece.method_7947();
                    if (uninserted > 0) {
                        mInsert.invoke(h.rootStorage(), matchedRes, uninserted, actionExec, actorEmpty);
                    }
                    break;
                }
            }
            return new RsWithdrawResult(true, given, matchedId, matchedName, "已从精致存储取出 " + matchedName + " x" + given + "。");
        } catch (Throwable t) {
            throw new ApiError(ErrorKind.FAILED, "mod_error", "Refined Storage withdraw failed: " + t.getMessage());
        }
    }

    // ---------------- Universal Fabric Transfer API (Sophisticated Storage / Backpacks / Lootr / Any Modded Container) ----------------

    private static Storage<ItemVariant> findItemStorage(class_3218 lvl, class_2338 pos) {
        Storage<ItemVariant> st = ItemStorage.SIDED.find(lvl, pos, null);
        if (st != null) return st;
        for (class_2350 dir : class_2350.values()) {
            st = ItemStorage.SIDED.find(lvl, pos, dir);
            if (st != null) return st;
        }
        return null;
    }

    @Fn("Inspect ANY modded container (Sophisticated Storage, Backpacks, Lootr, Drawers, Cobblemon containers, Chests) via Fabric Transfer API. Omit x/y/z to inspect the nearest container within 6 blocks.")
    public static StorageListResult storage_list(ServerCall call, StorageListArgs args) {
        NumenPlayer her = call.her();
        class_3218 lvl = her.method_51469();
        class_2338 targetPos = null;
        Storage<ItemVariant> st = null;

        if (args.x().isPresent() && args.y().isPresent() && args.z().isPresent()) {
            targetPos = new class_2338(args.x().get(), args.y().get(), args.z().get());
            st = findItemStorage(lvl, targetPos);
        } else {
            class_2338 o = her.method_24515();
            double bestD2 = Double.MAX_VALUE;
            for (int dx = -6; dx <= 6; dx++) {
                for (int dy = -3; dy <= 3; dy++) {
                    for (int dz = -6; dz <= 6; dz++) {
                        class_2338 p = o.method_10069(dx, dy, dz);
                        double d2 = dx * dx + dy * dy + dz * dz;
                        if (d2 >= bestD2) continue;
                        Storage<ItemVariant> cand = findItemStorage(lvl, p);
                        if (cand != null) {
                            targetPos = p;
                            st = cand;
                            bestD2 = d2;
                        }
                    }
                }
            }
        }
        if (st == null || targetPos == null) {
            return new StorageListResult(false, "", 0, 0, 0, List.of());
        }
        String q = args.query().orElse("").trim().toLowerCase(Locale.ROOT);
        Map<String, ItemEntry> merged = new LinkedHashMap<>();
        for (StorageView<ItemVariant> view : st) {
            if (view.isResourceBlank() || view.getAmount() <= 0) continue;
            class_1799 stack = view.getResource().toStack(1);
            String id = CobbleHelpers.stackIdOf(stack);
            String name = stack.method_7964().getString();
            if (!q.isEmpty() && !id.toLowerCase(Locale.ROOT).contains(q) && !name.toLowerCase(Locale.ROOT).contains(q)) {
                continue;
            }
            ItemEntry prev = merged.get(id);
            merged.put(id, new ItemEntry(id, name, (prev == null ? 0 : prev.amount()) + view.getAmount()));
        }
        List<ItemEntry> items = new ArrayList<>(merged.values());
        items.sort(Comparator.comparingLong(ItemEntry::amount).reversed());
        if (items.size() > 60) items = new ArrayList<>(items.subList(0, 60));
        class_2960 bid = class_7923.field_41175.method_10221(lvl.method_8320(targetPos).method_26204());
        return new StorageListResult(
            true, bid == null ? "container" : bid.toString(),
            targetPos.method_10263(), targetPos.method_10264(), targetPos.method_10260(),
            items
        );
    }

    @Fn("Deposit items into ANY modded container at (x,y,z) via Fabric Transfer API (Sophisticated Storage, Backpacks, Barrels, Drawers, etc.).")
    public static RsDepositResult storage_deposit(ServerCall call, StorageDepositArgs args) {
        NumenPlayer her = call.her();
        class_2338 pos = new class_2338(args.x(), args.y(), args.z());
        if (her.method_24515().method_10262(pos) > 100.0) {
            return new RsDepositResult(false, 0, "容器距离太远（超过 10 格），请先走近再存。");
        }
        Storage<ItemVariant> st = findItemStorage(her.method_51469(), pos);
        if (st == null || !st.supportsInsertion()) {
            return new RsDepositResult(false, 0, "该坐标不是可存入的模组容器。");
        }
        String query = args.item().orElse("all").trim().toLowerCase(Locale.ROOT);
        boolean all = query.isEmpty() || query.equals("all") || query.equals("*");
        int limit = args.count().orElse(Integer.MAX_VALUE);
        if (limit <= 0) limit = Integer.MAX_VALUE;

        long moved = 0;
        class_1661 inv = her.method_31548();
        try (Transaction tx = Transaction.openOuter()) {
            for (int i = 0; i < 36 && limit > 0; i++) {
                class_1799 stack = inv.method_5438(i);
                if (stack == null || stack.method_7960()) continue;
                String id = CobbleHelpers.stackIdOf(stack);
                String name = stack.method_7964().getString();
                if (all) {
                    if (isProtectedKeepItem(id)) continue;
                } else if (!id.toLowerCase(Locale.ROOT).contains(query) && !name.toLowerCase(Locale.ROOT).contains(query)) {
                    continue;
                }
                int want = Math.min(stack.method_7947(), limit);
                long ins = st.insert(ItemVariant.of(stack), want, tx);
                if (ins > 0) {
                    stack.method_7934((int) ins);
                    if (stack.method_7960()) inv.method_5447(i, class_1799.field_8037);
                    moved += ins;
                    limit -= (int) ins;
                }
            }
            tx.commit();
        }
        return moved > 0
            ? new RsDepositResult(true, moved, "已存入 " + moved + " 个物品到容器 (" + args.x() + "," + args.y() + "," + args.z() + ")。")
            : new RsDepositResult(false, 0, "没有匹配物品可存或容器已满。");
    }

    @Fn("Withdraw items from ANY modded container at (x,y,z) via Fabric Transfer API into your inventory.")
    public static RsWithdrawResult storage_withdraw(ServerCall call, StorageWithdrawArgs args) {
        NumenPlayer her = call.her();
        class_2338 pos = new class_2338(args.x(), args.y(), args.z());
        if (her.method_24515().method_10262(pos) > 100.0) {
            return new RsWithdrawResult(false, 0, "", "", "容器距离太远（超过 10 格），请先走近再取。");
        }
        Storage<ItemVariant> st = findItemStorage(her.method_51469(), pos);
        if (st == null || !st.supportsExtraction()) {
            return new RsWithdrawResult(false, 0, "", "", "该坐标不是可取出的模组容器。");
        }
        String q = args.item() == null ? "" : args.item().trim().toLowerCase(Locale.ROOT);
        int want = Math.max(1, Math.min(576, args.count().orElse(64)));

        ItemVariant targetVar = null;
        String matchedId = "";
        String matchedName = "";
        for (StorageView<ItemVariant> view : st) {
            if (view.isResourceBlank() || view.getAmount() <= 0) continue;
            class_1799 probe = view.getResource().toStack(1);
            String id = CobbleHelpers.stackIdOf(probe);
            String name = probe.method_7964().getString();
            if (id.toLowerCase(Locale.ROOT).contains(q) || name.toLowerCase(Locale.ROOT).contains(q)) {
                targetVar = view.getResource();
                matchedId = id;
                matchedName = name;
                break;
            }
        }
        if (targetVar == null) {
            return new RsWithdrawResult(false, 0, "", "", "容器里没找到匹配 '" + args.item() + "' 的物品。");
        }
        long taken = 0;
        try (Transaction tx = Transaction.openOuter()) {
            long ext = st.extract(targetVar, want, tx);
            if (ext > 0) {
                class_1799 sample = targetVar.toStack(1);
                int maxSt = Math.max(1, sample.method_7914());
                long left = ext;
                while (left > 0) {
                    int chunk = (int) Math.min(maxSt, left);
                    class_1799 piece = targetVar.toStack(chunk);
                    if (her.method_31548().method_7394(piece)) {
                        taken += chunk - piece.method_7947();
                        if (!piece.method_7960()) {
                            long unreturned = ext - taken;
                            if (unreturned > 0) st.insert(targetVar, unreturned, tx);
                            break;
                        }
                        left -= chunk;
                    } else {
                        taken += chunk - piece.method_7947();
                        long unreturned = ext - taken;
                        if (unreturned > 0) st.insert(targetVar, unreturned, tx);
                        break;
                    }
                }
            }
            tx.commit();
        }
        return taken > 0
            ? new RsWithdrawResult(true, taken, matchedId, matchedName, "已取出 " + matchedName + " x" + taken + "。")
            : new RsWithdrawResult(false, 0, matchedId, matchedName, "背包已满或无法取出。");
    }

    // ---------------- Server-side Vein Mining (连锁挖矿 / 批量拆建) ----------------

    @Fn("Server-side chain/vein mine identical connected blocks (ores, logs, planks, building dismantle) starting at (x,y,z). Uses your held tool with real durability and drops. Refuses to chain-mine block entities (chests/RS/machines) or beds for safety.")
    public static VeinMineResult vein_mine(ServerCall call, VeinMineArgs args) {
        NumenPlayer her = call.her();
        class_3218 lvl = her.method_51469();
        class_2338 start = new class_2338(args.x(), args.y(), args.z());
        if (her.method_24515().method_10262(start) > 64.0) {
            return new VeinMineResult(false, "", 0, "起始方块超过 8 格，请先走近再连锁挖掘。");
        }
        class_2680 startState = lvl.method_8320(start);
        if (startState.method_26215()) {
            return new VeinMineResult(false, "minecraft:air", 0, "该坐标是空气。");
        }
        class_2248 targetBlock = startState.method_26204();
        class_2960 bid = class_7923.field_41175.method_10221(targetBlock);
        String blockId = bid == null ? "unknown" : bid.toString();

        // Safety guard: never chain-destroy block entities (chests, RS terminals, healers, PCs), beds, waystones, or bedrock
        if (lvl.method_8321(start) != null
            || blockId.contains("bed")
            || blockId.contains("waystone")
            || blockId.contains("refinedstorage")
            || blockId.contains("bedrock")
            || startState.method_26214(lvl, start) < 0) {
            return new VeinMineResult(false, blockId, 0, "安全保护：不连锁挖掘容器/机器/床/传送石碑/基岩（" + blockId + "）。");
        }

        int maxBlocks = Math.max(1, Math.min(96, args.maxBlocks().orElse(48)));
        ArrayDeque<class_2338> q = new ArrayDeque<>();
        Set<class_2338> visited = new HashSet<>();
        q.add(start);
        visited.add(start);

        int mined = 0;
        while (!q.isEmpty() && mined < maxBlocks) {
            class_2338 cur = q.poll();
            class_2680 st = lvl.method_8320(cur);
            if (st.method_26204() != targetBlock) continue;
            if (lvl.method_8321(cur) != null) continue;
            if (her.field_13974.method_14266(cur)) {
                mined++;
                for (int dx = -1; dx <= 1; dx++) {
                    for (int dy = -1; dy <= 1; dy++) {
                        for (int dz = -1; dz <= 1; dz++) {
                            if (dx == 0 && dy == 0 && dz == 0) continue;
                            class_2338 nb = cur.method_10069(dx, dy, dz);
                            if (visited.size() < maxBlocks * 4 && visited.add(nb)) {
                                if (lvl.method_8320(nb).method_26204() == targetBlock) {
                                    q.add(nb);
                                }
                            }
                        }
                    }
                }
            }
        }
        return new VeinMineResult(mined > 0, blockId, mined, "连锁挖掘完成：" + blockId + " 共挖掉 " + mined + " 格。");
    }

    // ---------------- Unrestricted Modded Block / Item / Entity Use & GUI Control ----------------

    private static void equipIfRequested(NumenPlayer her, Optional<String> itemOpt) {
        if (itemOpt.isEmpty() || itemOpt.get().isBlank()) return;
        int slot = CobbleHelpers.findInventorySlot(her, itemOpt.get());
        if (slot < 0) {
            throw new ApiError(ErrorKind.NOT_FOUND, "背包里没有找到物品: " + itemOpt.get(), "Check inventory first");
        }
        class_1661 inv = her.method_31548();
        if (slot < 9) {
            inv.field_7545 = slot;
        } else {
            int sel = inv.field_7545;
            class_1799 cur = inv.method_5438(sel);
            class_1799 target = inv.method_5438(slot);
            inv.method_5447(sel, target);
            inv.method_5447(slot, cur);
        }
    }

    private static class_2350 parseSide(Optional<String> sideOpt) {
        if (sideOpt.isEmpty() || sideOpt.get().isBlank()) return class_2350.field_11036; // UP
        return switch (sideOpt.get().trim().toLowerCase(Locale.ROOT)) {
            case "down", "bottom" -> class_2350.field_11033;
            case "north" -> class_2350.field_11043;
            case "south" -> class_2350.field_11035;
            case "west" -> class_2350.field_11039;
            case "east" -> class_2350.field_11034;
            default -> class_2350.field_11036;
        };
    }

    @Fn("Right-click ANY modded block at (x,y,z) with zero cooldown (Waystones, Healer, PC, Pasture, Campfire Pot, Gacha Machine, Construction Wand, Anvil, etc.). Reports if a GUI opened.")
    public static UseResult use_block(ServerCall call, UseBlockArgs args) {
        NumenPlayer her = call.her();
        class_2338 pos = new class_2338(args.x(), args.y(), args.z());
        if (her.method_24515().method_10262(pos) > 64.0) {
            return new UseResult(false, "TOO_FAR", false, "", "方块超过 8 格，请先走近。");
        }
        equipIfRequested(her, args.item());
        boolean prevSneak = her.method_5715();
        if (args.sneak().isPresent()) her.method_5660(args.sneak().get());
        try {
            class_2350 side = parseSide(args.side());
            class_243 hitPos = new class_243(pos.method_10263() + 0.5, pos.method_10264() + 0.5, pos.method_10260() + 0.5);
            class_3965 hit = new class_3965(hitPos, side, pos, false);
            class_1799 held = her.method_31548().method_7391();
            class_1269 res = her.field_13974.method_14262(her, her.method_51469(), held, class_1268.field_5808, hit);
            boolean guiOpen = her.field_7512 != null && her.field_7512 != her.field_7498;
            String guiCls = guiOpen ? her.field_7512.getClass().getSimpleName() : "";
            return new UseResult(
                res.method_23665() || guiOpen,
                res.name(),
                guiOpen,
                guiCls,
                guiOpen ? ("已右键方块并打开界面 " + guiCls + "，可用 mod.api.gui_list() 查看槽位。") : ("右键方块结果: " + res.name())
            );
        } finally {
            her.method_5660(prevSneak);
        }
    }

    @Fn("Right-click ANY modded item in hand with zero cooldown (PokéNav, Smartphone, Compass, Construction Wand, Exposure Camera, Berry Pouch, Repel, Shiny Cookie, etc.).")
    public static UseResult use_item(ServerCall call, UseItemArgs args) {
        NumenPlayer her = call.her();
        equipIfRequested(her, args.item());
        boolean prevSneak = her.method_5715();
        if (args.sneak().isPresent()) her.method_5660(args.sneak().get());
        try {
            class_1799 held = her.method_31548().method_7391();
            String heldId = CobbleHelpers.stackIdOf(held);
            if (heldId.contains("smartphone")) {
                return new UseResult(
                    true,
                    "SMARTPHONE_READY",
                    false,
                    "",
                    "智能手机 (" + heldId + ") 的菜单界面在客户端渲染，请直接调用服务端手机功能：mod.api.phone_status() 查电量和已装升级，mod.api.phone_action(\"heal\"|\"craft\"|\"ender\"|\"rs\"|\"pc\"|\"shop\"|\"waystone\") 远程治疗/工作台/云箱/商店，mod.api.phone_ender_list/deposit/withdraw 存取云端末影箱，或直接 mod.api.rs_list/deposit/withdraw 无线存取精致存储！"
                );
            }
            class_1269 res = her.field_13974.method_14256(her, her.method_51469(), held, class_1268.field_5808);
            boolean guiOpen = her.field_7512 != null && her.field_7512 != her.field_7498;
            String guiCls = guiOpen ? her.field_7512.getClass().getSimpleName() : "";
            return new UseResult(
                res.method_23665() || guiOpen,
                res.name(),
                guiOpen,
                guiCls,
                "使用物品 " + heldId + " 结果: " + res.name() + (guiOpen ? ("（打开了界面 " + guiCls + "）") : "")
            );
        } finally {
            her.method_5660(prevSneak);
        }
    }

    @Fn("Right-click ANY modded entity by entityId (Trainers, NPCs, Villagers, Pokémon, Rideables, Statues).")
    public static UseResult use_entity(ServerCall call, UseEntityArgs args) {
        NumenPlayer her = call.her();
        class_1297 ent = her.method_51469().method_8469(args.entityId());
        if (ent == null) {
            return new UseResult(false, "NOT_FOUND", false, "", "找不到实体 ID " + args.entityId());
        }
        equipIfRequested(her, args.item());
        boolean prevSneak = her.method_5715();
        if (args.sneak().isPresent()) her.method_5660(args.sneak().get());
        try {
            class_1269 res = her.method_7287(ent, class_1268.field_5808);
            boolean guiOpen = her.field_7512 != null && her.field_7512 != her.field_7498;
            String guiCls = guiOpen ? her.field_7512.getClass().getSimpleName() : "";
            return new UseResult(res.method_23665() || guiOpen, res.name(), guiOpen, guiCls, "交互实体结果: " + res.name());
        } finally {
            her.method_5660(prevSneak);
        }
    }

    @Fn("Inspect slots of the currently open modded GUI screen (AbstractContainerMenu).")
    public static GuiListResult gui_list(ServerCall call) {
        NumenPlayer her = call.her();
        class_1703 menu = her.field_7512;
        if (menu == null || menu == her.field_7498) {
            return new GuiListResult(false, "", 0, List.of());
        }
        List<GuiSlotEntry> items = new ArrayList<>();
        int total = menu.field_7761.size();
        for (int i = 0; i < total; i++) {
            class_1735 slot = menu.field_7761.get(i);
            class_1799 st = slot.method_7677();
            if (st != null && !st.method_7960()) {
                items.add(new GuiSlotEntry(i, CobbleHelpers.stackIdOf(st), st.method_7964().getString(), st.method_7947()));
            }
        }
        return new GuiListResult(true, menu.getClass().getSimpleName(), total, items);
    }

    @Fn("Click a slot in the currently open modded GUI screen. Set quickMove=true to shift-click.")
    public static ActionResult gui_click(ServerCall call, GuiClickArgs args) {
        NumenPlayer her = call.her();
        class_1703 menu = her.field_7512;
        if (menu == null || menu == her.field_7498) {
            return new ActionResult(false, "当前没有打开任何模组界面。");
        }
        int slot = args.slot();
        if (slot < 0 || slot >= menu.field_7761.size()) {
            return new ActionResult(false, "槽位越界: " + slot + " (总槽位 " + menu.field_7761.size() + ")");
        }
        int btn = args.button().orElse(0);
        class_1713 clickType = args.quickMove().orElse(false) ? class_1713.field_7794 : class_1713.field_7790;
        menu.method_7593(slot, btn, clickType, her);
        menu.method_7623();
        return new ActionResult(true, "已点击槽位 " + slot + (args.quickMove().orElse(false) ? " (Shift快移)" : ""));
    }

    @Fn("Close the currently open modded GUI screen.")
    public static ActionResult gui_close(ServerCall call) {
        NumenPlayer her = call.her();
        if (her.field_7512 != null && her.field_7512 != her.field_7498) {
            her.method_14247();
            return new ActionResult(true, "已关闭当前模组界面。");
        }
        return new ActionResult(true, "当前没有打开界面。");
    }

    // ---------------- Full 233-Mod Encyclopedia (Search Items / Recipes / Mods) ----------------

    @Fn("Search ALL registered items & blocks across all 233 mods by Chinese name, English ID, or mod namespace.")
    public static SearchItemsResult search_items(ServerCall call, SearchItemsArgs args) {
        String q = args.query() == null ? "" : args.query().trim().toLowerCase(Locale.ROOT);
        String modFilter = args.modId().orElse("").trim().toLowerCase(Locale.ROOT);
        int limit = Math.max(1, Math.min(50, args.limit().orElse(25)));
        List<SearchItemEntry> res = new ArrayList<>();

        for (class_2960 id : class_7923.field_41178.method_10235()) {
            if (!modFilter.isEmpty() && !id.method_12836().toLowerCase(Locale.ROOT).contains(modFilter)) {
                continue;
            }
            class_1792 item = class_7923.field_41178.method_10223(id);
            class_1799 st = new class_1799(item);
            String full = id.toString();
            String name = st.method_7964().getString();
            if (q.isEmpty() || full.toLowerCase(Locale.ROOT).contains(q) || name.toLowerCase(Locale.ROOT).contains(q)) {
                boolean isBlk = class_7923.field_41175.method_10250(id);
                res.add(new SearchItemEntry(full, name, isBlk));
                if (res.size() >= limit) break;
            }
        }
        return new SearchItemsResult(res.size(), res);
    }

    @Fn("Look up crafting/smelting recipes for any vanilla or modded item by ID or Chinese name.")
    public static RecipeResult recipe(ServerCall call, RecipeArgs args) {
        NumenPlayer her = call.her();
        MinecraftServer server = her.method_5682();
        if (server == null) return new RecipeResult(0, List.of());
        String q = args.item() == null ? "" : args.item().trim().toLowerCase(Locale.ROOT);
        if (q.isEmpty()) return new RecipeResult(0, List.of());
        int limit = Math.max(1, Math.min(12, args.limit().orElse(6)));

        List<RecipeEntry> out = new ArrayList<>();
        var regAccess = server.method_30611();
        for (class_8786<?> holder : server.method_3772().method_8126()) {
            try {
                class_1860<?> rec = holder.comp_1933();
                class_1799 resStack = rec.method_8110(regAccess);
                if (resStack == null || resStack.method_7960()) continue;
                String outId = CobbleHelpers.stackIdOf(resStack);
                String outName = resStack.method_7964().getString();
                if (!outId.toLowerCase(Locale.ROOT).contains(q) && !outName.toLowerCase(Locale.ROOT).contains(q)) {
                    continue;
                }
                Map<String, Integer> ingCounts = new LinkedHashMap<>();
                for (class_1856 ing : rec.method_8117()) {
                    class_1799[] matching = ing.method_8105();
                    if (matching == null || matching.length == 0) continue;
                    String label = CobbleHelpers.stackIdOf(matching[0]) + "(" + matching[0].method_7964().getString() + ")";
                    ingCounts.merge(label, 1, Integer::sum);
                }
                List<String> ings = new ArrayList<>();
                for (var e : ingCounts.entrySet()) {
                    ings.add(e.getKey() + " x" + e.getValue());
                }
                out.add(new RecipeEntry(holder.comp_1932().toString(), outId, outName, resStack.method_7947(), ings));
                if (out.size() >= limit) break;
            } catch (Throwable ignored) {}
        }
        return new RecipeResult(out.size(), out);
    }

    @Fn("List loaded mod namespaces and registered item counts in this modpack. Optional query filters by mod ID.")
    public static ModListResult mod_list(ServerCall call, ModListArgs args) {
        String q = args.query().orElse("").trim().toLowerCase(Locale.ROOT);
        Map<String, Integer> counts = new HashMap<>();
        for (class_2960 id : class_7923.field_41178.method_10235()) {
            counts.merge(id.method_12836(), 1, Integer::sum);
        }
        List<ModEntry> list = new ArrayList<>();
        for (var e : counts.entrySet()) {
            if (!q.isEmpty() && !e.getKey().toLowerCase(Locale.ROOT).contains(q)) continue;
            list.add(new ModEntry(e.getKey(), e.getValue()));
        }
        list.sort(Comparator.comparingInt(ModEntry::itemCount).reversed());
        if (list.size() > 60) list = new ArrayList<>(list.subList(0, 60));
        return new ModListResult(counts.size(), list);
    }

    // ---------------- Cobblemon Smartphone + jo-smartphone-addon Full Headless Server Bridge ----------------

    private record PhoneSlot(int slot, class_1799 stack, String itemId) {}

    private static PhoneSlot findSmartphoneInInventory(NumenPlayer her) {
        Class<?> phoneCls = loadClassSafe("com.nbp.cobblemon_smartphone.item.SmartphoneItem");
        class_1661 inv = her.method_31548();
        for (int i = 0; i < inv.method_5439(); i++) {
            class_1799 st = inv.method_5438(i);
            if (st == null || st.method_7960()) continue;
            String id = CobbleHelpers.stackIdOf(st);
            if ((phoneCls != null && phoneCls.isInstance(st.method_7909())) || id.contains("smartphone")) {
                return new PhoneSlot(i, st, id);
            }
        }
        return null;
    }

    public static boolean hasSmartphone(NumenPlayer her) {
        return her != null && findSmartphoneInInventory(her) != null;
    }

    private static boolean isPhoneEnergyEnabled() {
        try {
            Class<?> modCls = loadClassSafe("com.nbp.cobblemon_smartphone.CobblemonSmartphone");
            if (modCls == null) return false;
            Object inst = modCls.getField("INSTANCE").get(null);
            Object cfg = modCls.getMethod("getConfig").invoke(inst);
            if (cfg == null) return false;
            Object energyCfg = cfg.getClass().getMethod("getEnergy").invoke(cfg);
            if (energyCfg == null) return false;
            Object en = energyCfg.getClass().getMethod("getEnableEnergy").invoke(energyCfg);
            return Boolean.TRUE.equals(en);
        } catch (Throwable ignored) {
            return false;
        }
    }

    private static int readPhoneEnergyMethod(class_1799 stack, String methodName) {
        try {
            Class<?> helperKt = loadClassSafe("com.nbp.cobblemon_smartphone.energy.SmartphoneEnergyHelperKt");
            if (helperKt == null) return -1;
            Object val = helperKt.getMethod(methodName, class_1799.class).invoke(null, stack);
            if (val instanceof Number n) return n.intValue();
        } catch (Throwable ignored) {}
        return -1;
    }

    private static BigInteger getCobbleDollarsBalance(NumenPlayer her) {
        try {
            Class<?> iface = loadClassSafe("fr.harmex.cobbledollars.common.utils.CobbleDollarsPlayer");
            if (iface != null && iface.isInstance(her)) {
                Object val = iface.getMethod("cobbleDollars$getCobbleDollars").invoke(her);
                if (val instanceof BigInteger bi) return bi;
            }
        } catch (Throwable ignored) {}
        return BigInteger.ZERO;
    }

    private static boolean setCobbleDollarsBalance(NumenPlayer her, BigInteger amount) {
        try {
            Class<?> iface = loadClassSafe("fr.harmex.cobbledollars.common.utils.CobbleDollarsPlayer");
            if (iface != null && iface.isInstance(her)) {
                iface.getMethod("cobbleDollars$setCobbleDollars", BigInteger.class).invoke(her, amount);
                return true;
            }
        } catch (Throwable ignored) {}
        return false;
    }

    private static Object getDefaultCobbleShop() {
        try {
            Class<?> cdCls = loadClassSafe("fr.harmex.cobbledollars.common.CobbleDollars");
            if (cdCls == null) return null;
            Object inst = cdCls.getField("INSTANCE").get(null);
            Object shopCfg = cdCls.getMethod("getShopConfig").invoke(inst);
            if (shopCfg == null) return null;
            Object ref = shopCfg.getClass().getMethod("getDefaultShop").invoke(shopCfg);
            if (ref == null) return null;
            return ref.getClass().getMethod("getShop").invoke(ref);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static Object getDefaultCobbleBank() {
        try {
            Class<?> cdCls = loadClassSafe("fr.harmex.cobbledollars.common.CobbleDollars");
            if (cdCls == null) return null;
            Object inst = cdCls.getField("INSTANCE").get(null);
            Object bankCfg = cdCls.getMethod("getBankConfig").invoke(inst);
            if (bankCfg == null) return null;
            Object ref = bankCfg.getClass().getMethod("getBank").invoke(bankCfg);
            if (ref == null) return null;
            return ref.getClass().getMethod("getBank").invoke(ref);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static String describeOfferStackName(class_1799 stack) {
        if (stack == null || stack.method_7960()) return "";
        String base = stack.method_7964().getString();
        String id = CobbleHelpers.stackIdOf(stack);
        if (id.contains("technical_machine")) {
            try {
                // Append component summary if TM move name isn't already in hover name
                String compStr = String.valueOf(stack.method_57353());
                int idx = compStr.indexOf("move=");
                if (idx >= 0) {
                    int end = compStr.indexOf('}', idx);
                    if (end < 0) end = Math.min(compStr.length(), idx + 32);
                    String mv = compStr.substring(idx + 5, end).replaceAll("[^A-Za-z0-9_]", "");
                    if (!mv.isEmpty() && !base.toLowerCase(Locale.ROOT).contains(mv.toLowerCase(Locale.ROOT))) {
                        return base + "(" + mv + ")";
                    }
                }
            } catch (Throwable ignored) {}
        }
        return base;
    }

    private static String formatPcScreen(NumenPlayer her) {
        StringBuilder sb = new StringBuilder();
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        sb.append("【手机PC屏幕】当前队伍(").append(party.occupied()).append("/6): ");
        List<String> partyParts = new ArrayList<>();
        for (int i = 0; i < 6; i++) {
            Pokemon p = party.get(i);
            if (p == null) continue;
            partyParts.add("#" + (i + 1) + (p.getShiny() ? "★" : "") + CobbleHelpers.speciesDisplay(p)
                + " Lv." + p.getLevel() + "(" + p.getCurrentHealth() + "/" + p.getMaxHealth() + ")");
        }
        sb.append(partyParts.isEmpty() ? "空" : String.join(", ", partyParts));

        PCStore pc = Cobblemon.INSTANCE.getStorage().getPC(her);
        int totalBoxes = pc.getBoxes().size();
        int totalPcMons = 0;
        List<String> boxLines = new ArrayList<>();
        int listed = 0;
        for (int b = 0; b < totalBoxes; b++) {
            PCBox box = pc.getBoxes().get(b);
            List<String> entries = new ArrayList<>();
            for (int s = 0; s < 30; s++) {
                Pokemon p = box.get(s);
                if (p == null) continue;
                totalPcMons++;
                if (listed < 30) {
                    entries.add("格" + (s + 1) + ":" + (p.getShiny() ? "★" : "") + CobbleHelpers.speciesDisplay(p) + " Lv." + p.getLevel());
                    listed++;
                }
            }
            if (!entries.isEmpty()) {
                boxLines.add("箱" + (b + 1) + "[" + String.join(", ", entries) + "]");
            }
        }
        sb.append("\nPC箱子(共").append(totalBoxes).append("箱 / ").append(totalPcMons).append("只宝可梦): ");
        if (totalPcMons == 0) {
            sb.append("目前所有PC箱子都是空的。");
        } else {
            sb.append(String.join(" | ", boxLines));
            if (totalPcMons > listed) sb.append(" ...其余 ").append(totalPcMons - listed).append(" 只可用 cobble.mon.pc(box) 查看");
        }
        sb.append("\n操作提示: 用 cobble.mon.pc(箱号) 看任意整箱，用 cobble.mon.pc_swap({partySlot=1..6, box=箱号, boxSlot=格号}) 直接存取交换，无需弹出客户端界面！");
        return sb.toString();
    }

    private static String formatPokedexScreen(NumenPlayer her) {
        try {
            PokedexManager dex = Cobblemon.INSTANCE.getPlayerDataManager().getPokedexData(her);
            int seen = 0;
            int caught = 0;
            List<String> caughtSample = new ArrayList<>();
            for (var entry : dex.getSpeciesRecords().entrySet()) {
                PokedexEntryProgress prog = dex.getHighestKnowledgeForSpecies(entry.getKey());
                if (prog == PokedexEntryProgress.OWNED) {
                    caught++;
                    seen++;
                    if (caughtSample.size() < 20) {
                        Species sp = PokemonSpecies.INSTANCE.getByIdentifier(entry.getKey());
                        caughtSample.add(sp != null ? sp.getTranslatedName().getString() : entry.getKey().method_12832());
                    }
                } else if (prog == PokedexEntryProgress.SEEN) {
                    seen++;
                }
            }
            return "【手机宝可梦图鉴】已收服 " + caught + " 种 / 已见过 " + seen + " 种"
                + (caughtSample.isEmpty() ? "" : ("\n已收服列表: " + String.join(", ", caughtSample) + (caught > caughtSample.size() ? " ..." : "")))
                + "\n查任意宝可梦种族值/进化/刷新群系请调 mod.api.phone_pokeinfo({query='宝可梦名'})。";
        } catch (Throwable t) {
            return "读取宝可梦图鉴失败: " + t.getMessage();
        }
    }

    private static String formatEnderScreen(NumenPlayer her) {
        StorageListResult res = phoneEnderListInternal(her, "");
        if (res.items().isEmpty()) {
            return "【手机云端末影箱】目前是空的（27格全空）。可用 mod.api.phone_ender_deposit / phone_ender_withdraw 随时存取。";
        }
        List<String> parts = new ArrayList<>();
        for (int i = 0; i < Math.min(25, res.items().size()); i++) {
            ItemEntry it = res.items().get(i);
            parts.add(it.name() + " x" + it.amount());
        }
        return "【手机云端末影箱】共 " + res.items().size() + " 种物品: " + String.join(", ", parts)
            + "\n操作提示: 用 mod.api.phone_ender_deposit / phone_ender_withdraw 直接存取。";
    }

    private static String formatRsScreen(NumenPlayer her) {
        RsListResult res = rs_list_internal(her, "", 16);
        if (!res.found()) {
            return "【手机无线精致存储】当前未连接到精致存储网络（请确认手机已绑定或身处 RS 终端附近）。";
        }
        List<String> parts = new ArrayList<>();
        for (int i = 0; i < Math.min(25, res.items().size()); i++) {
            ItemEntry it = res.items().get(i);
            parts.add(it.name() + " x" + it.amount());
        }
        return "【手机无线精致存储】已直连 " + res.block() + " @(" + res.x() + "," + res.y() + "," + res.z() + ")"
            + "，库存共 " + res.totalStored() + " 件（" + res.matched() + " 种）："
            + (parts.isEmpty() ? "空" : String.join(", ", parts))
            + "\n操作提示: 直接调 mod.api.rs_list / rs_deposit / rs_withdraw 零界面跨维度存取！";
    }

    private static RsListResult rs_list_internal(NumenPlayer her, String query, int radius) {
        RsHandle h = findNearestRsStorage(her, radius);
        if (h == null) {
            return new RsListResult(false, "", 0, 0, 0, 0, 0, List.of());
        }
        try {
            String q = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
            Method mGetAll = h.rootStorage().getClass().getMethod("getAll");
            Object allObj = mGetAll.invoke(h.rootStorage());
            Class<?> itemResCls = loadClassSafe("com.refinedmods.refinedstorage.common.support.resource.ItemResource");
            List<ItemEntry> matched = new ArrayList<>();
            long total = 0;
            if (allObj instanceof Collection<?> col && itemResCls != null) {
                Method mRes = null;
                Method mAmt = null;
                Method mToStack = itemResCls.getMethod("toItemStack");
                for (Object ra : col) {
                    if (ra == null) continue;
                    if (mRes == null) {
                        mRes = ra.getClass().getMethod("resource");
                        mAmt = ra.getClass().getMethod("amount");
                    }
                    Object res = mRes.invoke(ra);
                    long amt = ((Number) mAmt.invoke(ra)).longValue();
                    if (!itemResCls.isInstance(res)) continue;
                    total += amt;
                    class_1799 st = (class_1799) mToStack.invoke(res);
                    String id = CobbleHelpers.stackIdOf(st);
                    String name = st.method_7964().getString();
                    if (q.isEmpty() || id.toLowerCase(Locale.ROOT).contains(q) || name.toLowerCase(Locale.ROOT).contains(q)) {
                        matched.add(new ItemEntry(id, name, amt));
                    }
                }
            }
            matched.sort(Comparator.comparingLong(ItemEntry::amount).reversed());
            List<ItemEntry> trimmed = matched.size() > 60 ? new ArrayList<>(matched.subList(0, 60)) : matched;
            return new RsListResult(true, h.blockId(), h.pos().method_10263(), h.pos().method_10264(), h.pos().method_10260(), total, matched.size(), trimmed);
        } catch (Throwable t) {
            return new RsListResult(false, "", 0, 0, 0, 0, 0, List.of());
        }
    }

    private static String executeSmartphoneHeal(NumenPlayer her) {
        long nowSec = System.currentTimeMillis() / 1000L;
        int cdSec = 120;
        long remain = 0;
        try {
            Class<?> modCls = loadClassSafe("com.nbp.cobblemon_smartphone.CobblemonSmartphone");
            if (modCls != null) {
                Object inst = modCls.getField("INSTANCE").get(null);
                Object cfg = modCls.getMethod("getConfig").invoke(inst);
                Object cds = cfg.getClass().getMethod("getCooldowns").invoke(cfg);
                cdSec = ((Number) cds.getClass().getMethod("getHealButton").invoke(cds)).intValue();
            }
            Class<?> cdCls = loadClassSafe("com.nbp.cobblemon_smartphone.network.handler.HealPokemonCooldowns");
            if (cdCls != null) {
                Object inst = cdCls.getField("INSTANCE").get(null);
                Object mapObj = cdCls.getMethod("getLastHealUse").invoke(inst);
                if (mapObj instanceof Map<?, ?> m) {
                    Object lastObj = m.get(her.method_5667());
                    if (lastObj instanceof Number n) {
                        long elapsed = nowSec - n.longValue();
                        if (elapsed < cdSec) {
                            remain = cdSec - elapsed;
                        }
                    }
                }
            }
        } catch (Throwable ignored) {}

        if (remain > 0) {
            return "【手机远程治疗】还在冷却中，剩余 " + remain + " 秒（冷却期间也可去找治疗机或用伤药）。";
        }

        // Invoke native HealPokemonHandler first so cooldown & sounds match normal players
        try {
            Class<?> hCls = loadClassSafe("com.nbp.cobblemon_smartphone.network.handler.HealPokemonHandler");
            if (hCls != null) {
                Object inst = hCls.getField("INSTANCE").get(null);
                hCls.getMethod("execute", class_3222.class, boolean.class).invoke(inst, her, Boolean.TRUE);
            }
        } catch (Throwable ignored) {}

        // Verify party is genuinely healed (fallback direct heal if handler skipped fake player)
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        boolean anyHurt = false;
        for (int i = 0; i < 6; i++) {
            Pokemon p = party.get(i);
            if (p != null && (p.getCurrentHealth() < p.getMaxHealth() || p.isFainted() || p.getStatus() != null)) {
                anyHurt = true;
                break;
            }
        }
        if (anyHurt) {
            party.heal();
        }
        List<String> parts = new ArrayList<>();
        for (int i = 0; i < 6; i++) {
            Pokemon p = party.get(i);
            if (p == null) continue;
            parts.add("#" + (i + 1) + CobbleHelpers.speciesDisplay(p) + " " + p.getCurrentHealth() + "/" + p.getMaxHealth());
        }
        return "【手机远程治疗】已把全队 " + party.occupied() + " 只宝可梦满血治愈！当前状态: "
            + (parts.isEmpty() ? "队伍为空" : String.join(", ", parts));
    }

    @Fn("Inspect the Cobblemon Smartphone in your inventory: whether battery energy is enabled (usually disabled = free infinite use!), CobbleDollars balance, RS wireless link, and ALL headless server-side apps you can read & operate directly.")
    public static PhoneStatusResult phone_status(ServerCall call) {
        NumenPlayer her = call.her();
        PhoneSlot ps = findSmartphoneInInventory(her);
        if (ps == null) {
            return new PhoneStatusResult(false, "", -1, false, 0, 0, "0", false, "", 0, 0, 0, List.of(), "背包里没有智能手机 (cobblemon_smartphone:*_smartphone)。");
        }
        boolean energyEnabled = isPhoneEnergyEnabled();
        int energy = energyEnabled ? readPhoneEnergyMethod(ps.stack(), "getEnergy") : -1;
        int maxEnergy = energyEnabled ? readPhoneEnergyMethod(ps.stack(), "getMaxEnergy") : 0;
        String balance = getCobbleDollarsBalance(her).toString();

        List<String> apps = new ArrayList<>(List.of("pc", "heal", "ender", "craft", "shop", "waystone", "pokedex", "pokeinfo", "gps", "structure"));
        class_4208 loc = readRsNetworkLocation(ps.stack());
        boolean rsLinked = (loc != null);
        if (rsLinked) apps.add(2, "rs");
        String rsDim = rsLinked ? loc.comp_2207().method_29177().toString() : "";
        int rx = rsLinked ? loc.comp_2208().method_10263() : 0;
        int ry = rsLinked ? loc.comp_2208().method_10264() : 0;
        int rz = rsLinked ? loc.comp_2208().method_10260() : 0;

        String energyText = energyEnabled
            ? ("，电量 " + energy + "/" + maxEnergy)
            : "，无需耗电（整合包已关闭手机耗电限制，零耗电无限可用！）";
        String rsText = rsLinked
            ? ("，已无线绑定精致存储 @ " + rsDim + " (" + rx + "," + ry + "," + rz + ")")
            : "，未绑定精致存储";
        String msg = "持有智能手机 " + ps.itemId() + " (槽位 " + ps.slot() + ")" + energyText
            + "，宝可梦币余额: " + balance + rsText
            + "。\n你的手机已接入服务端无头直读模式（不用弹客户端画面也能直接看全屏内容并操作！），支持应用: " + String.join(", ", apps)
            + "。\n直接调 mod.api.phone_action('pc'|'heal'|'rs'|'ender'|'craft'|'shop'|'waystone'|'pokedex') 看屏幕并操作，或调 phone_craft / phone_shop / phone_buy / phone_sell / phone_waystones / phone_warp / phone_pokeinfo / phone_locate。";
        return new PhoneStatusResult(true, ps.itemId(), ps.slot(), energyEnabled, energy, maxEnergy, balance, rsLinked, rsDim, rx, ry, rz, apps, msg);
    }

    @Fn("Open and READ a Cobblemon Smartphone app directly on the server (headless screen — returns full live screen contents you can immediately read and act on!). Supported actions: 'pc', 'heal', 'rs', 'ender', 'craft', 'shop', 'waystone', 'pokedex', 'pokeinfo', 'gps', 'structure'.")
    public static PhoneActionResult phone_action(ServerCall call, PhoneActionArgs args) {
        NumenPlayer her = call.her();
        PhoneSlot ps = findSmartphoneInInventory(her);
        if (ps == null) {
            return new PhoneActionResult(false, "", false, "", "", "背包里没有智能手机，请先让老大给你一部手机。");
        }
        String raw = args.action() == null ? "" : args.action().trim().toLowerCase(Locale.ROOT);
        switch (raw) {
            case "pc", "电脑", "宝可梦电脑" -> {
                String scr = formatPcScreen(her);
                return new PhoneActionResult(true, "pc", true, "SmartphonePC", scr, scr);
            }
            case "heal", "治疗", "回复", "回血" -> {
                String scr = executeSmartphoneHeal(her);
                return new PhoneActionResult(true, "heal", true, "SmartphoneHeal", scr, scr);
            }
            case "rs", "grid", "refinedstorage", "精致存储", "终端" -> {
                String scr = formatRsScreen(her);
                return new PhoneActionResult(true, "rs", true, "SmartphoneRS", scr, scr);
            }
            case "ender", "cloud", "末影箱", "云箱", "云存储" -> {
                String scr = formatEnderScreen(her);
                return new PhoneActionResult(true, "ender", true, "SmartphoneEnder", scr, scr);
            }
            case "craft", "crafting", "工作台", "合成" -> {
                String scr = "【手机便携 3x3 工作台】已就绪！无需弹窗，直接调 mod.api.phone_craft({item='物品名或ID', count=数量}) 即可用背包材料远程 3x3 合成（不确定配方可先调 mod.api.recipe({item='物品名'}) 查询）。";
                return new PhoneActionResult(true, "craft", true, "SmartphoneCraft", scr, scr);
            }
            case "shop", "cobbledollars", "商店", "银行", "商城" -> {
                PhoneShopResult shop = phone_shop(call, new PhoneShopArgs(Optional.empty()));
                return new PhoneActionResult(shop.ok(), "shop", shop.ok(), "SmartphoneShop", shop.message(), shop.message());
            }
            case "waystone", "waystones", "warp", "传送", "传送石", "传送石碑" -> {
                PhoneWaystonesResult ws = phone_waystones(call);
                return new PhoneActionResult(ws.ok(), "waystone", ws.ok(), "SmartphoneWaystones", ws.message(), ws.message());
            }
            case "pokedex", "图鉴" -> {
                String scr = formatPokedexScreen(her);
                return new PhoneActionResult(true, "pokedex", true, "SmartphonePokedex", scr, scr);
            }
            case "pokeinfo", "百科", "宝可梦百科" -> {
                String scr = "【手机宝可梦百科】已就绪！直接调 mod.api.phone_pokeinfo({query='宝可梦中英文名或图鉴号'}) 查种族值、属性、特性、进化条件和刷新群系。";
                return new PhoneActionResult(true, "pokeinfo", true, "SmartphonePokeInfo", scr, scr);
            }
            case "gps", "biome", "群系", "群系雷达", "导航" -> {
                String scr = "【手机群系雷达】已就绪！直接调 mod.api.phone_locate({kind='biome', query='群系名如cherry/desert/ocean'}) 搜索最近群系坐标。";
                return new PhoneActionResult(true, "gps", true, "SmartphoneGPS", scr, scr);
            }
            case "structure", "遗迹", "结构", "结构罗盘", "遗迹罗盘" -> {
                String scr = "【手机结构罗盘】已就绪！直接调 mod.api.phone_locate({kind='structure', query='结构名如村庄/village/神殿/gym'}) 搜索最近遗迹坐标。";
                return new PhoneActionResult(true, "structure", true, "SmartphoneStructure", scr, scr);
            }
            default -> {
                return new PhoneActionResult(false, raw, false, "", "",
                    "不支持的手机功能 '" + raw + "'，支持: pc / heal / rs / ender / craft / shop / waystone / pokedex / pokeinfo / gps / structure。");
            }
        }
    }

    @Fn("Craft ANY 3x3 crafting recipe anywhere using your Cobblemon Smartphone portable crafting table and ingredients in your inventory!")
    public static PhoneCraftResult phone_craft(ServerCall call, PhoneCraftArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new PhoneCraftResult(false, "", "", 0, "背包里没有智能手机，无法使用便携工作台。");
        }
        MinecraftServer server = her.method_5682();
        if (server == null) return new PhoneCraftResult(false, "", "", 0, "server unavailable");
        String q = args.item() == null ? "" : args.item().trim().toLowerCase(Locale.ROOT);
        if (q.isEmpty()) throw new ApiError(ErrorKind.BAD_ARGUMENT, "item is required", "Pass item ID or Chinese name");
        int times = Math.max(1, Math.min(64, args.count().orElse(1)));

        var regAccess = server.method_30611();
        List<class_1860<?>> candidates = new ArrayList<>();
        for (class_8786<?> holder : server.method_3772().method_8126()) {
            try {
                class_1860<?> rec = holder.comp_1933();
                if (rec.method_17716() != class_3956.field_17545) continue; // CRAFTING only
                class_1799 out = rec.method_8110(regAccess);
                if (out == null || out.method_7960()) continue;
                String id = CobbleHelpers.stackIdOf(out).toLowerCase(Locale.ROOT);
                String name = out.method_7964().getString().toLowerCase(Locale.ROOT);
                String path = id.contains(":") ? id.substring(id.indexOf(':') + 1) : id;
                if (id.equals(q) || path.equals(q) || name.equals(q)) {
                    candidates.add(0, rec);
                } else if (id.contains(q) || name.contains(q)) {
                    candidates.add(rec);
                }
            } catch (Throwable ignored) {}
        }
        if (candidates.isEmpty()) {
            return new PhoneCraftResult(false, "", "", 0, "未找到匹配 '" + args.item() + "' 的 3x3 工作台合成配方（可先用 mod.api.recipe 查询）。");
        }

        class_1661 inv = her.method_31548();
        String lastMissing = "";
        for (class_1860<?> rec : candidates) {
            List<class_1856> reqs = new ArrayList<>();
            for (class_1856 ing : rec.method_8117()) {
                if (ing != null && !ing.method_8103()) reqs.add(ing);
            }
            if (reqs.isEmpty()) continue;

            // Check how many times (up to `times`) we can craft using current inventory
            int[] virtualAvail = new int[36];
            for (int i = 0; i < 36; i++) {
                class_1799 st = inv.method_5438(i);
                virtualAvail[i] = (st == null || st.method_7960()) ? 0 : st.method_7947();
            }

            int canCraft = 0;
            List<int[]> perCraftPlans = new ArrayList<>();
            List<String> missingNames = new ArrayList<>();
            for (int t = 0; t < times; t++) {
                int[] usedThisTurn = new int[36];
                boolean okTurn = true;
                missingNames.clear();
                for (class_1856 ing : reqs) {
                    int foundSlot = -1;
                    for (int i = 0; i < 36; i++) {
                        if (virtualAvail[i] - usedThisTurn[i] <= 0) continue;
                        class_1799 st = inv.method_5438(i);
                        if (st != null && !st.method_7960() && ing.method_8093(st)) {
                            foundSlot = i;
                            break;
                        }
                    }
                    if (foundSlot < 0) {
                        okTurn = false;
                        class_1799[] opts = ing.method_8105();
                        if (opts != null && opts.length > 0) {
                            missingNames.add(opts[0].method_7964().getString());
                        }
                    } else {
                        usedThisTurn[foundSlot]++;
                    }
                }
                if (!okTurn) break;
                for (int i = 0; i < 36; i++) virtualAvail[i] -= usedThisTurn[i];
                perCraftPlans.add(usedThisTurn);
                canCraft++;
            }

            if (canCraft == 0) {
                if (lastMissing.isEmpty() && !missingNames.isEmpty()) {
                    lastMissing = String.join(", ", missingNames);
                }
                continue;
            }

            // Execute actual consumption
            for (int[] plan : perCraftPlans) {
                for (int i = 0; i < 36; i++) {
                    if (plan[i] <= 0) continue;
                    class_1799 st = inv.method_5438(i);
                    if (st != null && !st.method_7960()) {
                        st.method_7934(plan[i]);
                        if (st.method_7960()) inv.method_5447(i, class_1799.field_8037);
                    }
                }
            }
            class_1799 proto = rec.method_8110(regAccess);
            String outId = CobbleHelpers.stackIdOf(proto);
            String outName = proto.method_7964().getString();
            int totalOut = proto.method_7947() * canCraft;
            int remaining = totalOut;
            int maxStack = Math.max(1, proto.method_7914());
            while (remaining > 0) {
                int batch = Math.min(remaining, maxStack);
                class_1799 give = proto.method_46651(batch);
                if (!inv.method_7394(give) || !give.method_7960()) {
                    her.method_5775(give);
                }
                remaining -= batch;
            }
            inv.method_5431();
            return new PhoneCraftResult(true, outId, outName, totalOut,
                "【手机便携工作台】已成功合成 " + outName + " x" + totalOut + "（执行 " + canCraft + " 次配方）！");
        }
        return new PhoneCraftResult(false, "", "", 0,
            "【手机便携工作台】背包材料不足，无法合成 '" + args.item() + "'" + (lastMissing.isEmpty() ? "。" : ("，缺少: " + lastMissing + "（如果家里RS有材料可先 mod.api.rs_withdraw 取出）。")));
    }

    @Fn("Browse the CobbleDollars Shop & Bank via your Cobblemon Smartphone: view your real CobbleDollars balance, purchasable shop offers (Poké Balls, Exp Candies, TMs), and sellable bank items.")
    public static PhoneShopResult phone_shop(ServerCall call, PhoneShopArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new PhoneShopResult(false, "0", 0, List.of(), List.of(), "背包里没有智能手机。");
        }
        String bal = getCobbleDollarsBalance(her).toString();
        String q = args.query().orElse("").trim().toLowerCase(Locale.ROOT);
        List<ShopOfferEntry> offers = new ArrayList<>();
        List<String> catNames = new ArrayList<>();
        int totalOffers = 0;
        try {
            Object shop = getDefaultCobbleShop();
            if (shop != null) {
                Object catsObj = shop.getClass().getMethod("getCategories").invoke(shop);
                if (catsObj instanceof List<?> cats) {
                    for (Object cat : cats) {
                        String cName = String.valueOf(cat.getClass().getMethod("getName").invoke(cat));
                        catNames.add(cName);
                        Object offsObj = cat.getClass().getMethod("getOffers").invoke(cat);
                        if (offsObj instanceof List<?> offs) {
                            for (Object off : offs) {
                                totalOffers++;
                                Object itemsObj = off.getClass().getMethod("getItems").invoke(off);
                                BigInteger price = (BigInteger) off.getClass().getMethod("getPrice").invoke(off);
                                if (itemsObj instanceof List<?> stacks && !stacks.isEmpty() && stacks.get(0) instanceof class_1799 st) {
                                    String id = CobbleHelpers.stackIdOf(st);
                                    String nm = describeOfferStackName(st);
                                    if (q.isEmpty() || cName.toLowerCase(Locale.ROOT).contains(q)
                                        || id.toLowerCase(Locale.ROOT).contains(q)
                                        || nm.toLowerCase(Locale.ROOT).contains(q)) {
                                        if (offers.size() < 40) {
                                            offers.add(new ShopOfferEntry(cName, id, nm, price.toString()));
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        } catch (Throwable ignored) {}

        List<ShopOfferEntry> bankOffers = new ArrayList<>();
        try {
            Object bank = getDefaultCobbleBank();
            if (bank != null) {
                Object mapObj = bank.getClass().getMethod("getOffers").invoke(bank);
                if (mapObj instanceof Map<?, ?> bmap) {
                    for (Object off : bmap.keySet()) {
                        Object itemsObj = off.getClass().getMethod("getItems").invoke(off);
                        BigInteger price = (BigInteger) off.getClass().getMethod("getPrice").invoke(off);
                        if (itemsObj instanceof List<?> stacks && !stacks.isEmpty() && stacks.get(0) instanceof class_1799 st) {
                            String id = CobbleHelpers.stackIdOf(st);
                            String nm = st.method_7964().getString();
                            if (q.isEmpty() || id.toLowerCase(Locale.ROOT).contains(q) || nm.toLowerCase(Locale.ROOT).contains(q)) {
                                if (bankOffers.size() < 20) {
                                    bankOffers.add(new ShopOfferEntry("Bank回收", id, nm, price.toString()));
                                }
                            }
                        }
                    }
                }
            }
        } catch (Throwable ignored) {}

        StringBuilder sb = new StringBuilder();
        sb.append("【手机宝可梦商店】当前余额: ").append(bal).append(" CobbleDollars");
        if (!catNames.isEmpty()) sb.append(" | 分类: ").append(String.join(", ", catNames));
        sb.append("\n商品(匹配 ").append(offers.size()).append("/").append(totalOffers).append("): ");
        List<String> preview = new ArrayList<>();
        for (int i = 0; i < Math.min(18, offers.size()); i++) {
            ShopOfferEntry o = offers.get(i);
            preview.add(o.name() + "(" + o.price() + "币)");
        }
        sb.append(preview.isEmpty() ? "无匹配商品" : String.join(", ", preview));
        if (!bankOffers.isEmpty()) {
            List<String> bprev = new ArrayList<>();
            for (int i = 0; i < Math.min(8, bankOffers.size()); i++) {
                ShopOfferEntry b = bankOffers.get(i);
                bprev.add(b.name() + "=" + b.price() + "币");
            }
            sb.append("\n银行回收价示例: ").append(String.join(", ", bprev));
        }
        sb.append("\n操作提示: 用 mod.api.phone_buy({item='商品名', count=数量}) 购买，用 mod.api.phone_sell({item='all或物品名'}) 卖货换币！");
        return new PhoneShopResult(true, bal, totalOffers, offers, bankOffers, sb.toString());
    }

    @Fn("Buy items from the CobbleDollars Shop via your Cobblemon Smartphone (deducts real CobbleDollars and adds items to your inventory).")
    public static PhoneTradeResult phone_buy(ServerCall call, PhoneBuyArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new PhoneTradeResult(false, "", "", 0, "0", "0", "背包里没有智能手机。");
        }
        String q = args.item() == null ? "" : args.item().trim().toLowerCase(Locale.ROOT);
        if (q.isEmpty()) throw new ApiError(ErrorKind.BAD_ARGUMENT, "item is required", "Pass item ID or Chinese name");
        int count = Math.max(1, Math.min(256, args.count().orElse(1)));
        BigInteger bal = getCobbleDollarsBalance(her);

        try {
            Object shop = getDefaultCobbleShop();
            if (shop == null) return new PhoneTradeResult(false, "", "", 0, "0", bal.toString(), "商店配置不可用。");
            class_1799 matchedStack = null;
            BigInteger unitPrice = null;
            String matchedName = "";
            Object catsObj = shop.getClass().getMethod("getCategories").invoke(shop);
            if (catsObj instanceof List<?> cats) {
                for (Object cat : cats) {
                    Object offsObj = cat.getClass().getMethod("getOffers").invoke(cat);
                    if (!(offsObj instanceof List<?> offs)) continue;
                    for (Object off : offs) {
                        Object itemsObj = off.getClass().getMethod("getItems").invoke(off);
                        BigInteger price = (BigInteger) off.getClass().getMethod("getPrice").invoke(off);
                        if (!(itemsObj instanceof List<?> stacks) || stacks.isEmpty() || !(stacks.get(0) instanceof class_1799 st)) continue;
                        String id = CobbleHelpers.stackIdOf(st).toLowerCase(Locale.ROOT);
                        String nm = describeOfferStackName(st);
                        String nmLow = nm.toLowerCase(Locale.ROOT);
                        String path = id.contains(":") ? id.substring(id.indexOf(':') + 1) : id;
                        if (id.equals(q) || path.equals(q) || nmLow.equals(q)) {
                            matchedStack = st;
                            unitPrice = price;
                            matchedName = nm;
                            break;
                        }
                        if (matchedStack == null && (id.contains(q) || nmLow.contains(q))) {
                            matchedStack = st;
                            unitPrice = price;
                            matchedName = nm;
                        }
                    }
                    if (matchedStack != null && (CobbleHelpers.stackIdOf(matchedStack).equalsIgnoreCase(q) || matchedName.equalsIgnoreCase(q))) break;
                }
            }
            if (matchedStack == null || unitPrice == null) {
                return new PhoneTradeResult(false, "", "", 0, "0", bal.toString(), "商店里没找到 '" + args.item() + "'（先调 mod.api.phone_shop 查看商品）。");
            }
            BigInteger total = unitPrice.multiply(BigInteger.valueOf(count));
            if (bal.compareTo(total) < 0) {
                return new PhoneTradeResult(false, CobbleHelpers.stackIdOf(matchedStack), matchedName, 0, total.toString(), bal.toString(),
                    "余额不足！买 " + matchedName + " x" + count + " 需要 " + total + " 币，当前只有 " + bal + " 币。");
            }
            BigInteger nextBal = bal.subtract(total);
            if (!setCobbleDollarsBalance(her, nextBal)) {
                return new PhoneTradeResult(false, CobbleHelpers.stackIdOf(matchedStack), matchedName, 0, total.toString(), bal.toString(), "扣款失败。");
            }
            class_1661 inv = her.method_31548();
            int rem = count * Math.max(1, matchedStack.method_7947());
            int maxSt = Math.max(1, matchedStack.method_7914());
            while (rem > 0) {
                int batch = Math.min(rem, maxSt);
                class_1799 give = matchedStack.method_46651(batch);
                if (!inv.method_7394(give) || !give.method_7960()) {
                    her.method_5775(give);
                }
                rem -= batch;
            }
            inv.method_5431();
            return new PhoneTradeResult(true, CobbleHelpers.stackIdOf(matchedStack), matchedName, count, total.toString(), nextBal.toString(),
                "【手机商城】已花 " + total + " 币买下 " + matchedName + " x" + count + "，剩余余额: " + nextBal + " 币！");
        } catch (Throwable t) {
            return new PhoneTradeResult(false, "", "", 0, "0", bal.toString(), "购买异常: " + t.getMessage());
        }
    }

    @Fn("Sell eligible items (gems, ingots, relic coins, nuggets, pearls, etc.) from your inventory to the CobbleDollars Bank via your Smartphone.")
    public static PhoneTradeResult phone_sell(ServerCall call, PhoneSellArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new PhoneTradeResult(false, "", "", 0, "0", "0", "背包里没有智能手机。");
        }
        BigInteger bal = getCobbleDollarsBalance(her);
        String q = args.item().orElse("all").trim().toLowerCase(Locale.ROOT);
        boolean sellAll = q.isEmpty() || q.equals("all") || q.equals("*");
        int limit = args.count().orElse(Integer.MAX_VALUE);
        if (limit <= 0) limit = Integer.MAX_VALUE;

        try {
            Object bank = getDefaultCobbleBank();
            if (bank == null) return new PhoneTradeResult(false, "", "", 0, "0", bal.toString(), "银行配置不可用。");
            Method mGetPrice = bank.getClass().getMethod("getPrice", class_1799.class);
            class_1661 inv = her.method_31548();
            BigInteger earned = BigInteger.ZERO;
            int soldTotal = 0;
            String lastId = "";
            String lastName = "";
            for (int i = 0; i < 36 && soldTotal < limit; i++) {
                class_1799 st = inv.method_5438(i);
                if (st == null || st.method_7960()) continue;
                String id = CobbleHelpers.stackIdOf(st);
                String nm = st.method_7964().getString();
                if (sellAll) {
                    if (isProtectedKeepItem(id)) continue;
                } else {
                    if (!id.toLowerCase(Locale.ROOT).contains(q) && !nm.toLowerCase(Locale.ROOT).contains(q)) continue;
                }
                BigInteger unit = (BigInteger) mGetPrice.invoke(bank, st);
                if (unit == null || unit.compareTo(BigInteger.ZERO) <= 0) continue;
                int take = Math.min(st.method_7947(), limit - soldTotal);
                st.method_7934(take);
                if (st.method_7960()) inv.method_5447(i, class_1799.field_8037);
                earned = earned.add(unit.multiply(BigInteger.valueOf(take)));
                soldTotal += take;
                lastId = id;
                lastName = nm;
            }
            if (soldTotal <= 0) {
                return new PhoneTradeResult(false, "", "", 0, "0", bal.toString(), "背包里没有银行收购的匹配物品（可先调 mod.api.phone_shop 看银行回收清单）。");
            }
            inv.method_5431();
            BigInteger nextBal = bal.add(earned);
            setCobbleDollarsBalance(her, nextBal);
            return new PhoneTradeResult(true, lastId, lastName, soldTotal, earned.toString(), nextBal.toString(),
                "【手机银行】已卖出 " + soldTotal + " 件物品，入账 " + earned + " 币，当前余额: " + nextBal + " 币！");
        } catch (Throwable t) {
            return new PhoneTradeResult(false, "", "", 0, "0", bal.toString(), "卖出异常: " + t.getMessage());
        }
    }

    @SuppressWarnings("unchecked")
    private static List<Object> collectAllWaystones(MinecraftServer server) {
        List<Object> out = new ArrayList<>();
        try {
            Class<?> apiCls = loadClassSafe("net.blay09.mods.waystones.api.WaystonesAPI");
            if (apiCls == null) return out;
            Object streamObj = apiCls.getMethod("getAllWaystones", MinecraftServer.class).invoke(null, server);
            if (streamObj instanceof Stream<?> st) {
                st.forEach(w -> {
                    if (w != null) out.add(w);
                });
            }
        } catch (Throwable ignored) {}
        return out;
    }

    @Fn("List all available Waystones via your Cobblemon Smartphone warp app (names, dimensions, coordinates, and distances).")
    public static PhoneWaystonesResult phone_waystones(ServerCall call) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new PhoneWaystonesResult(false, 0, List.of(), "背包里没有智能手机。");
        }
        MinecraftServer server = her.method_5682();
        if (server == null) return new PhoneWaystonesResult(false, 0, List.of(), "server unavailable");

        List<WaystoneEntry> entries = new ArrayList<>();
        String myDim = her.method_51469().method_27983().method_29177().toString();
        class_2338 myPos = her.method_24515();
        try {
            for (Object ws : collectAllWaystones(server)) {
                Boolean valid = (Boolean) ws.getClass().getMethod("isValid").invoke(ws);
                if (!Boolean.TRUE.equals(valid)) continue;
                class_2561 nameComp = (class_2561) ws.getClass().getMethod("getEffectiveName").invoke(ws);
                String name = nameComp != null ? nameComp.getString() : "";
                if (name.isBlank()) name = "(未命名石碑)";
                class_5321<?> dimKey = (class_5321<?>) ws.getClass().getMethod("getDimension").invoke(ws);
                String dim = dimKey != null ? dimKey.method_29177().toString() : "";
                class_2338 pos = (class_2338) ws.getClass().getMethod("getPos").invoke(ws);
                int x = pos != null ? pos.method_10263() : 0;
                int y = pos != null ? pos.method_10264() : 0;
                int z = pos != null ? pos.method_10260() : 0;
                int dist = dim.equals(myDim) && pos != null ? (int) Math.round(Math.sqrt(pos.method_10262(myPos))) : -1;
                entries.add(new WaystoneEntry(name, dim, x, y, z, dist));
            }
        } catch (Throwable ignored) {}

        entries.sort(Comparator.comparingInt(w -> w.distance() < 0 ? Integer.MAX_VALUE : w.distance()));
        if (entries.isEmpty()) {
            return new PhoneWaystonesResult(true, 0, List.of(), "【手机传送石】世界里目前还没有记录到可用的传送石碑。");
        }
        List<String> lines = new ArrayList<>();
        for (int i = 0; i < Math.min(20, entries.size()); i++) {
            WaystoneEntry w = entries.get(i);
            lines.add(w.name() + "(" + w.dimension().replace("minecraft:", "") + " " + w.x() + "," + w.y() + "," + w.z()
                + (w.distance() >= 0 ? (" " + w.distance() + "m") : "") + ")");
        }
        String msg = "【手机传送石】共找到 " + entries.size() + " 座传送石碑: " + String.join(" | ", lines)
            + "\n操作提示: 直接调 mod.api.phone_warp({name='石碑名'}) 即可远程传送！";
        return new PhoneWaystonesResult(true, entries.size(), entries.size() > 30 ? new ArrayList<>(entries.subList(0, 30)) : entries, msg);
    }

    @Fn("Teleport via your Cobblemon Smartphone Waystones app to a named Waystone.")
    public static ActionResult phone_warp(ServerCall call, PhoneWarpArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new ActionResult(false, "背包里没有智能手机。");
        }
        MinecraftServer server = her.method_5682();
        if (server == null) return new ActionResult(false, "server unavailable");
        String q = args.name() == null ? "" : args.name().trim().toLowerCase(Locale.ROOT);
        if (q.isEmpty()) return new ActionResult(false, "请提供目标传送石碑名称（先调 mod.api.phone_waystones 查看列表）。");

        try {
            Object target = null;
            String targetName = "";
            for (Object ws : collectAllWaystones(server)) {
                Boolean valid = (Boolean) ws.getClass().getMethod("isValid").invoke(ws);
                if (!Boolean.TRUE.equals(valid)) continue;
                class_2561 nc = (class_2561) ws.getClass().getMethod("getEffectiveName").invoke(ws);
                String nm = nc != null ? nc.getString() : "";
                if (nm.equalsIgnoreCase(q)) {
                    target = ws;
                    targetName = nm;
                    break;
                }
                if (target == null && nm.toLowerCase(Locale.ROOT).contains(q)) {
                    target = ws;
                    targetName = nm;
                }
            }
            if (target == null) {
                return new ActionResult(false, "没找到名为 '" + args.name() + "' 的传送石碑（请调 mod.api.phone_waystones 确认名称）。");
            }
            @SuppressWarnings("unchecked")
            class_5321<net.minecraft.class_1937> dimKey = (class_5321<net.minecraft.class_1937>) target.getClass().getMethod("getDimension").invoke(target);
            class_2338 pos = (class_2338) target.getClass().getMethod("getPos").invoke(target);
            class_3218 targetLvl = server.method_3847(dimKey);
            if (targetLvl == null || pos == null) {
                return new ActionResult(false, "目标维度或坐标不可用: " + targetName);
            }
            // Try WaystonesAPI forceTeleport first; fallback cleanly to ServerPlayer.teleportTo
            boolean moved = false;
            try {
                Class<?> apiCls = loadClassSafe("net.blay09.mods.waystones.api.WaystonesAPI");
                Class<?> wsIface = loadClassSafe("net.blay09.mods.waystones.api.Waystone");
                Class<?> ctxIface = loadClassSafe("net.blay09.mods.waystones.api.WaystoneTeleportContext");
                if (apiCls != null && wsIface != null && ctxIface != null) {
                    Object eitherCtx = apiCls.getMethod("createUncheckedCustomTeleportContext", class_1297.class, wsIface).invoke(null, her, target);
                    Optional<?> optCtx = (Optional<?>) eitherCtx.getClass().getMethod("left").invoke(eitherCtx);
                    if (optCtx.isPresent()) {
                        Object resEither = apiCls.getMethod("forceTeleport", ctxIface).invoke(null, optCtx.get());
                        Optional<?> okLeft = (Optional<?>) resEither.getClass().getMethod("left").invoke(resEither);
                        moved = okLeft.isPresent();
                    }
                }
            } catch (Throwable ignored) {}
            if (!moved) {
                her.method_14251(targetLvl, pos.method_10263() + 0.5, pos.method_10264() + 1.0, pos.method_10260() + 0.5, her.method_36454(), her.method_36455());
            }
            return new ActionResult(true, "【手机传送石】已传送到「" + targetName + "」(" + dimKey.method_29177() + " " + pos.method_10263() + "," + pos.method_10264() + "," + pos.method_10260() + ")！");
        } catch (Throwable t) {
            return new ActionResult(false, "传送失败: " + t.getMessage());
        }
    }

    @Fn("Look up any Pokémon's detailed PokeInfo encyclopedia entry via your Cobblemon Smartphone (supports Chinese name, English name, or national dex number): types, base stats, abilities, evolutions, and spawn biomes.")
    public static PhonePokeInfoResult phone_pokeinfo(ServerCall call, PhonePokeInfoArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new PhonePokeInfoResult(false, 0, "", "", "", List.of(), List.of(), List.of(), "背包里没有智能手机。");
        }
        String q = args.query() == null ? "" : args.query().trim();
        if (q.isEmpty()) throw new ApiError(ErrorKind.BAD_ARGUMENT, "query is required", "Pass Pokémon Chinese/English name or dex number");
        String qLow = q.toLowerCase(Locale.ROOT);

        try {
            // Resolve dexNumber via Cobblemon Species registry (supports Chinese localized names too!)
            int dexNum = -1;
            String displayName = q;
            try {
                dexNum = Integer.parseInt(q);
            } catch (NumberFormatException ignored) {}
            if (dexNum <= 0) {
                for (Species sp : PokemonSpecies.INSTANCE.getImplemented()) {
                    String en = sp.getName().toLowerCase(Locale.ROOT);
                    String zh = sp.getTranslatedName().getString().toLowerCase(Locale.ROOT);
                    if (en.equals(qLow) || zh.equals(qLow)) {
                        dexNum = sp.getNationalPokedexNumber();
                        displayName = sp.getTranslatedName().getString() + "(" + sp.getName() + ")";
                        break;
                    }
                }
            }
            if (dexNum <= 0) {
                for (Species sp : PokemonSpecies.INSTANCE.getImplemented()) {
                    String en = sp.getName().toLowerCase(Locale.ROOT);
                    String zh = sp.getTranslatedName().getString().toLowerCase(Locale.ROOT);
                    if (en.contains(qLow) || zh.contains(qLow)) {
                        dexNum = sp.getNationalPokedexNumber();
                        displayName = sp.getTranslatedName().getString() + "(" + sp.getName() + ")";
                        break;
                    }
                }
            }
            Class<?> provCls = loadClassSafe("com.nbp.cobblemon_smartphone.util.PokeInfoDataProvider");
            if (provCls == null || dexNum <= 0) {
                return new PhonePokeInfoResult(false, 0, "", "", "", List.of(), List.of(), List.of(), "手机百科里没查到宝可梦 '" + q + "'。");
            }
            Object prov = provCls.getField("INSTANCE").get(null);
            Object detail = provCls.getMethod("getDetail", int.class, String.class).invoke(prov, dexNum, "");
            if (detail == null) {
                return new PhonePokeInfoResult(false, dexNum, displayName, "", "", List.of(), List.of(), List.of(), "未找到图鉴 #" + dexNum + " 的详细资料。");
            }
            String pType = String.valueOf(detail.getClass().getMethod("getPrimaryType").invoke(detail));
            Object sTypeObj = detail.getClass().getMethod("getSecondaryType").invoke(detail);
            String types = (sTypeObj != null && !String.valueOf(sTypeObj).isBlank()) ? (pType + "/" + sTypeObj) : pType;

            Object stats = detail.getClass().getMethod("getBaseStats").invoke(detail);
            String statsStr = "";
            if (stats != null) {
                int hp = ((Number) stats.getClass().getMethod("getHp").invoke(stats)).intValue();
                int atk = ((Number) stats.getClass().getMethod("getAttack").invoke(stats)).intValue();
                int def = ((Number) stats.getClass().getMethod("getDefence").invoke(stats)).intValue();
                int spa = ((Number) stats.getClass().getMethod("getSpecialAttack").invoke(stats)).intValue();
                int spd = ((Number) stats.getClass().getMethod("getSpecialDefence").invoke(stats)).intValue();
                int spe = ((Number) stats.getClass().getMethod("getSpeed").invoke(stats)).intValue();
                int tot = ((Number) stats.getClass().getMethod("getTotal").invoke(stats)).intValue();
                statsStr = "HP=" + hp + " 攻=" + atk + " 防=" + def + " 特攻=" + spa + " 特防=" + spd + " 速=" + spe + " (总和=" + tot + ")";
            }

            List<String> abilities = new ArrayList<>();
            Object abObj = detail.getClass().getMethod("getAbilities").invoke(detail);
            if (abObj instanceof List<?> abs) {
                for (Object a : abs) abilities.add(String.valueOf(a.getClass().getMethod("getName").invoke(a)));
            }

            List<String> evos = new ArrayList<>();
            Object evObj = detail.getClass().getMethod("getEvolutions").invoke(detail);
            if (evObj instanceof List<?> evList) {
                for (Object e : evList) evos.add(String.valueOf(e.getClass().getMethod("getTargetName").invoke(e)));
            }

            List<String> biomes = new ArrayList<>();
            Object bioObj = detail.getClass().getMethod("getSpawnBiomes").invoke(detail);
            if (bioObj instanceof List<?> bList) {
                for (int i = 0; i < Math.min(12, bList.size()); i++) biomes.add(String.valueOf(bList.get(i)));
            }

            String msg = "【手机宝可梦百科】#" + dexNum + " " + displayName + " | 属性: " + types
                + "\n种族值: " + statsStr
                + (abilities.isEmpty() ? "" : ("\n特性: " + String.join(", ", abilities)))
                + (evos.isEmpty() ? "" : ("\n进化分支: " + String.join(", ", evos)))
                + (biomes.isEmpty() ? "" : ("\n常见刷新群系: " + String.join(", ", biomes)));
            return new PhonePokeInfoResult(true, dexNum, displayName, types, statsStr, abilities, evos, biomes, msg);
        } catch (Throwable t) {
            return new PhonePokeInfoResult(false, 0, "", "", "", List.of(), List.of(), List.of(), "查询手机百科失败: " + t.getMessage());
        }
    }

    @Fn("Use your Cobblemon Smartphone GPS Biome Radar (kind='biome') or Structure Compass (kind='structure') to locate the nearest biome or structure in the current dimension.")
    public static PhoneLocateResult phone_locate(ServerCall call, PhoneLocateArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new PhoneLocateResult(false, "", "", "", 0, 0, 0, 0, "背包里没有智能手机。");
        }
        class_3218 lvl = her.method_51469();
        MinecraftServer server = her.method_5682();
        if (lvl == null || server == null) return new PhoneLocateResult(false, "", "", "", 0, 0, 0, 0, "world unavailable");

        String kindRaw = args.kind() == null ? "biome" : args.kind().trim().toLowerCase(Locale.ROOT);
        boolean isStruct = kindRaw.contains("struct") || kindRaw.contains("遗迹") || kindRaw.contains("结构") || kindRaw.contains("建筑");
        String q = args.query() == null ? "" : args.query().trim().toLowerCase(Locale.ROOT);
        if (q.isEmpty()) throw new ApiError(ErrorKind.BAD_ARGUMENT, "query is required", "Pass biome or structure name/ID");
        class_2338 origin = her.method_24515();

        if (!isStruct) {
            try {
                class_2378<class_1959> reg = server.method_30611().method_30530(class_7924.field_41236);
                Set<class_2960> matchedIds = new HashSet<>();
                Map<class_2960, String> displayNames = new HashMap<>();
                reg.method_40270().forEach(ref -> {
                    Optional<class_5321<class_1959>> kOpt = ref.method_40230();
                    if (kOpt.isEmpty()) return;
                    class_2960 id = kOpt.get().method_29177();
                    String idStr = id.toString().toLowerCase(Locale.ROOT);
                    String transKey = "biome." + id.method_12836() + "." + id.method_12832();
                    String disp = class_2561.method_43471(transKey).getString();
                    if (idStr.contains(q) || disp.toLowerCase(Locale.ROOT).contains(q)) {
                        matchedIds.add(id);
                        displayNames.put(id, disp.equals(transKey) ? id.method_12832() : disp);
                    }
                });
                if (matchedIds.isEmpty()) {
                    return new PhoneLocateResult(false, "biome", "", "", 0, 0, 0, 0, "【手机群系雷达】未找到匹配 '" + args.query() + "' 的群系（可尝试英文关键词如 cherry / desert / beach / plains / jungle）。");
                }
                Pair<class_2338, class_6880<class_1959>> found = lvl.method_42108(
                    holder -> holder.method_40230().map(k -> matchedIds.contains(k.method_29177())).orElse(false),
                    origin,
                    6400,
                    32,
                    64
                );
                if (found == null || found.getFirst() == null) {
                    return new PhoneLocateResult(false, "biome", "", "", 0, 0, 0, 0, "【手机群系雷达】在周围 6400 格内未搜索到 '" + args.query() + "' 群系。");
                }
                class_2338 p = found.getFirst();
                class_2960 hitId = found.getSecond().method_40230().map(class_5321::method_29177).orElse(null);
                String idStr = hitId != null ? hitId.toString() : "";
                String name = hitId != null ? displayNames.getOrDefault(hitId, idStr) : args.query();
                int dist = (int) Math.round(Math.hypot(p.method_10263() - origin.method_10263(), p.method_10260() - origin.method_10260()));
                return new PhoneLocateResult(true, "biome", idStr, name, p.method_10263(), p.method_10264(), p.method_10260(), dist,
                    "【手机群系雷达】找到最近「" + name + "」(" + idStr + ") @ (" + p.method_10263() + ", ~" + p.method_10264() + ", " + p.method_10260() + ")，水平距离约 " + dist + " 格！");
            } catch (Throwable t) {
                return new PhoneLocateResult(false, "biome", "", "", 0, 0, 0, 0, "群系雷达搜索失败: " + t.getMessage());
            }
        } else {
            try {
                Class<?> transCls = loadClassSafe("com.jostar.smartphoners.structurelocalization.StructureNameTranslations");
                Method mFindTrans = transCls != null ? transCls.getMethod("findTranslation", String.class) : null;
                class_2378<class_3195> reg = server.method_30611().method_30530(class_7924.field_41246);
                List<class_6880<class_3195>> holders = new ArrayList<>();
                Map<class_2960, String> displayNames = new HashMap<>();
                reg.method_40270().forEach(ref -> {
                    Optional<class_5321<class_3195>> kOpt = ref.method_40230();
                    if (kOpt.isEmpty()) return;
                    class_2960 id = kOpt.get().method_29177();
                    String idStr = id.toString();
                    String disp = "";
                    if (mFindTrans != null) {
                        try {
                            Object tr = mFindTrans.invoke(null, idStr);
                            if (tr instanceof String s && !s.isBlank()) disp = s;
                        } catch (Throwable ignored) {}
                    }
                    if (disp.isEmpty()) {
                        String tk = "structure." + id.method_12836() + "." + id.method_12832();
                        String d2 = class_2561.method_43471(tk).getString();
                        disp = d2.equals(tk) ? id.method_12832() : d2;
                    }
                    if (idStr.toLowerCase(Locale.ROOT).contains(q) || disp.toLowerCase(Locale.ROOT).contains(q)) {
                        holders.add(ref);
                        displayNames.put(id, disp);
                    }
                });
                if (holders.isEmpty()) {
                    return new PhoneLocateResult(false, "structure", "", "", 0, 0, 0, 0, "【手机结构罗盘】未找到匹配 '" + args.query() + "' 的遗迹/结构（可尝试 village / gym / temple / monument / mansion）。");
                }
                Pair<class_2338, class_6880<class_3195>> found = lvl.method_14178().method_12129().method_12103(
                    lvl,
                    class_6885.method_40242(holders),
                    origin,
                    100,
                    false
                );
                if (found == null || found.getFirst() == null) {
                    return new PhoneLocateResult(false, "structure", "", "", 0, 0, 0, 0, "【手机结构罗盘】在周围 100 区块（1600 格）内未找到 '" + args.query() + "'。");
                }
                class_2338 p = found.getFirst();
                class_2960 hitId = found.getSecond().method_40230().map(class_5321::method_29177).orElse(null);
                String idStr = hitId != null ? hitId.toString() : "";
                String name = hitId != null ? displayNames.getOrDefault(hitId, idStr) : args.query();
                int dist = (int) Math.round(Math.hypot(p.method_10263() - origin.method_10263(), p.method_10260() - origin.method_10260()));
                return new PhoneLocateResult(true, "structure", idStr, name, p.method_10263(), origin.method_10264(), p.method_10260(), dist,
                    "【手机结构罗盘】找到最近「" + name + "」(" + idStr + ") @ (" + p.method_10263() + ", ?, " + p.method_10260() + ")，水平距离约 " + dist + " 格！");
            } catch (Throwable t) {
                return new PhoneLocateResult(false, "structure", "", "", 0, 0, 0, 0, "结构罗盘搜索失败: " + t.getMessage());
            }
        }
    }

    private static StorageListResult phoneEnderListInternal(NumenPlayer her, String query) {
        if (findSmartphoneInInventory(her) == null) {
            return new StorageListResult(false, "no_smartphone", 0, 0, 0, List.of());
        }
        String q = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        class_1730 ender = her.method_7274();
        Map<String, ItemEntry> merged = new LinkedHashMap<>();
        for (int i = 0; i < ender.method_5439(); i++) {
            class_1799 st = ender.method_5438(i);
            if (st == null || st.method_7960()) continue;
            String id = CobbleHelpers.stackIdOf(st);
            String name = st.method_7964().getString();
            if (!q.isEmpty() && !id.toLowerCase(Locale.ROOT).contains(q) && !name.toLowerCase(Locale.ROOT).contains(q)) {
                continue;
            }
            ItemEntry prev = merged.get(id);
            merged.put(id, new ItemEntry(id, name, (prev == null ? 0 : prev.amount()) + st.method_7947()));
        }
        List<ItemEntry> out = new ArrayList<>(merged.values());
        out.sort(Comparator.comparingLong(ItemEntry::amount).reversed());
        return new StorageListResult(true, "smartphone:ender_chest", her.method_24515().method_10263(), her.method_24515().method_10264(), her.method_24515().method_10260(), out);
    }

    @Fn("List items inside your cloud Ender Chest directly via your Cobblemon Smartphone (27 slots, works anywhere).")
    public static StorageListResult phone_ender_list(ServerCall call, PhoneEnderListArgs args) {
        return phoneEnderListInternal(call.her(), args.query().orElse(""));
    }

    @Fn("Deposit items from your inventory into your cloud Ender Chest directly via your Cobblemon Smartphone.")
    public static RsDepositResult phone_ender_deposit(ServerCall call, PhoneEnderDepositArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new RsDepositResult(false, 0, "背包里没有智能手机。");
        }
        String query = args.item().orElse("all").trim().toLowerCase(Locale.ROOT);
        boolean depositAll = query.isEmpty() || query.equals("all") || query.equals("*");
        int remainingLimit = args.count().orElse(Integer.MAX_VALUE);
        if (remainingLimit <= 0) remainingLimit = Integer.MAX_VALUE;

        class_1661 inv = her.method_31548();
        class_1730 ender = her.method_7274();
        long moved = 0;
        for (int i = 0; i < 36 && remainingLimit > 0; i++) {
            class_1799 st = inv.method_5438(i);
            if (st == null || st.method_7960()) continue;
            String id = CobbleHelpers.stackIdOf(st);
            String name = st.method_7964().getString();
            if (depositAll) {
                if (isProtectedKeepItem(id)) continue;
            } else {
                if (!id.toLowerCase(Locale.ROOT).contains(query) && !name.toLowerCase(Locale.ROOT).contains(query)) continue;
            }
            int want = Math.min(st.method_7947(), remainingLimit);
            class_1799 toPut = st.method_46651(want);
            class_1799 leftover = ender.method_5491(toPut);
            int inserted = want - (leftover == null || leftover.method_7960() ? 0 : leftover.method_7947());
            if (inserted > 0) {
                st.method_7934(inserted);
                if (st.method_7960()) inv.method_5447(i, class_1799.field_8037);
                moved += inserted;
                remainingLimit -= inserted;
            }
        }
        ender.method_5431();
        return moved > 0
            ? new RsDepositResult(true, moved, "已通过手机把 " + moved + " 个物品存入云端末影箱。")
            : new RsDepositResult(false, 0, "没有可存入云端末影箱的匹配物品（或云箱已满）。");
    }

    @Fn("Withdraw items from your cloud Ender Chest into your inventory directly via your Cobblemon Smartphone.")
    public static RsWithdrawResult phone_ender_withdraw(ServerCall call, PhoneEnderWithdrawArgs args) {
        NumenPlayer her = call.her();
        if (findSmartphoneInInventory(her) == null) {
            return new RsWithdrawResult(false, 0, "", "", "背包里没有智能手机。");
        }
        String q = args.item() == null ? "" : args.item().trim().toLowerCase(Locale.ROOT);
        if (q.isEmpty()) throw new ApiError(ErrorKind.BAD_ARGUMENT, "item is required", "Pass an item ID or Chinese name");
        int want = Math.max(1, Math.min(256, args.count().orElse(64)));

        class_1730 ender = her.method_7274();
        long taken = 0;
        String matchedId = "";
        String matchedName = "";
        for (int i = 0; i < ender.method_5439() && taken < want; i++) {
            class_1799 st = ender.method_5438(i);
            if (st == null || st.method_7960()) continue;
            String id = CobbleHelpers.stackIdOf(st);
            String name = st.method_7964().getString();
            if (!id.toLowerCase(Locale.ROOT).contains(q) && !name.toLowerCase(Locale.ROOT).contains(q)) continue;
            int chunk = (int) Math.min(st.method_7947(), want - taken);
            class_1799 piece = st.method_46651(chunk);
            if (her.method_31548().method_7394(piece)) {
                int moved = chunk - piece.method_7947();
                st.method_7934(moved);
                if (st.method_7960()) ender.method_5447(i, class_1799.field_8037);
                taken += moved;
                matchedId = id;
                matchedName = name;
            }
        }
        ender.method_5431();
        return taken > 0
            ? new RsWithdrawResult(true, taken, matchedId, matchedName, "已通过手机从云端末影箱取出 " + matchedName + " x" + taken + "。")
            : new RsWithdrawResult(false, 0, "", "", "云端末影箱里没找到匹配 '" + args.item() + "' 的物品。");
    }

    // ---------------- Full YSM Interactive Emotes & Model Animation Discovery ----------------

    @Fn("Play a cute YSM body animation / emote (auto-stops cleanly). Supports: 'pat' (摸头回应), 'hug' (抱抱), 'happy' (开心), 'wave'/'highfive' (挥手/击掌), 'nod'/'shy'/'blush' (点头/害羞), 'sit' (坐下), 'eat'/'rice'/'cabbage' (吃大白饭/干饭), 'extra0'..'extra7', 'stop', or any animation name returned by mod.api.ysm_anims().")
    public static ActionResult emote(ServerCall call, EmoteArgs args) {
        NumenPlayer her = call.her();
        MinecraftServer server = her.method_5682();
        if (server == null) return new ActionResult(false, "server unavailable");
        String act = args.action() == null ? "" : args.action().trim();
        if (act.isEmpty()) return new ActionResult(false, "action is required");
        int holdSec = args.seconds().orElse(4);
        String resolved = CompanionPolish.playEmote(server, her, act, holdSec, true);
        if (resolved == null) {
            return new ActionResult(false, "未能播放动作 '" + act + "'（请用 mod.api.ysm_anims() 查看当前模型可用动作列表）。");
        }
        if ("stop".equals(resolved)) {
            return new ActionResult(true, "已停止当前 YSM 动作。");
        }
        return new ActionResult(true, "已播放 YSM 动作: " + resolved + " (请求=" + act + ")");
    }

    @Fn("Discover ALL real decrypted animation names available on your current YSM model (e.g. fatfish_blue.ysm extra0..extra7, 吃大白饭, carryon:princess, sit, etc.).")
    public static YsmAnimsResult ysm_anims(ServerCall call) {
        NumenPlayer her = call.her();
        MinecraftServer server = her.method_5682();
        if (server == null) return new YsmAnimsResult(0, List.of());
        List<String> anims = CompanionPolish.discoverYsmAnims(server, her);
        return new YsmAnimsResult(anims.size(), anims);
    }
}
