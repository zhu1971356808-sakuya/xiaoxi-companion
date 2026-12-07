package com.xiaoxi.cobblenumen;

import com.dwinovo.numen.api.CompanionEvent;
import com.dwinovo.numen.api.NumenApi;
import com.dwinovo.numen.api.NumenPlugins;
import net.fabricmc.api.ModInitializer;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

public final class XiaoXiCobbleNumenMod implements ModInitializer {
    public static final Logger LOG = LoggerFactory.getLogger("xiaoxi_cobblemon_numen");
    private static volatile NumenApi numenApi;

    public static NumenApi numen() {
        return numenApi;
    }

    @Override
    public void onInitialize() {
        try {
            NumenPlugins.register("cobble", numen -> {
                numenApi = numen;
                numen.registerEventType("qq_order", true);
                numen.registerEventType("cobble_alert", true);
                numen.registerEventType("owner_touch", true);
                numen.registerEventType("dim_follow", false);
                numen.api(
                    "mon",
                    "Cobblemon Pokémon control: party, PC, send out/recall, scan wild/shinies, throw Pokéballs (overworld & battle), turn-based battles, use candies/potions/stones/mints/held items, evolve, heal at Healing Machine, inspect owner crosshair target, sleep beside owner, and notify QQ.",
                    CobbleApi.class
                );
                numen.contributeBodyState(CobbleHelpers::formatBodyState);
                numen.on(CompanionEvent.SPAWN, RealtimeBridge::onCompanionSpawn);
                numen.on(CompanionEvent.REMOVE, RealtimeBridge::onCompanionRemove);
                LOG.info("[xiaoxi_cobblemon_numen] Registered cobble.mon.* Lua API, body state, and urgent events with Numen.");
            });
            NumenPlugins.register("mod", numen -> {
                numen.api(
                    "api",
                    "Full modpack integration: Headless Cobblemon Smartphone (phone_status/phone_action/phone_craft/phone_shop/phone_buy/phone_sell/phone_waystones/phone_warp/phone_pokeinfo/phone_locate/phone_ender_list/phone_ender_deposit/phone_ender_withdraw — returns full live screen text directly without client GUI popups), Refined Storage 2.0 direct & wireless-via-Smartphone access (rs_list/rs_deposit/rs_withdraw), universal Fabric modded containers (storage_list/storage_deposit/storage_withdraw), server-side vein mining (vein_mine), modded block/item/entity interaction & GUI control (use_block/use_item/use_entity/gui_list/gui_click/gui_close), YSM body animations (emote/ysm_anims), and 233-mod item/recipe search (search_items/recipe/mod_list).",
                    ModpackApi.class
                );
                LOG.info("[xiaoxi_cobblemon_numen] Registered mod.api.* full-modpack + headless smartphone + YSM emote Lua API with Numen.");
            });
        } catch (Throwable t) {
            LOG.error("[xiaoxi_cobblemon_numen] Failed to register Numen plugin (game keeps running): {}", t.toString(), t);
        }

        CompanionPolish.register();
        ServerTickEvents.END_SERVER_TICK.register(RealtimeBridge::onServerTick);
        ServerLifecycleEvents.SERVER_STOPPING.register(RealtimeBridge::onServerStopping);
        LOG.info("[xiaoxi_cobblemon_numen] v2.2.0 initialized successfully (Cobblemon + Full Headless Smartphone + Wireless RS + Chat Split + Full YSM Emotes).");
    }
}
