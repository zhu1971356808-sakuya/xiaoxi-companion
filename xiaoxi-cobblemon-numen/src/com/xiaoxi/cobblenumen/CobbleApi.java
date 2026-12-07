package com.xiaoxi.cobblenumen;

import com.cobblemon.mod.common.Cobblemon;
import com.cobblemon.mod.common.api.battles.model.PokemonBattle;
import com.cobblemon.mod.common.api.battles.model.actor.BattleActor;
import com.cobblemon.mod.common.api.item.PokemonSelectingItem;
import com.cobblemon.mod.common.api.moves.Move;
import com.cobblemon.mod.common.api.pokemon.evolution.Evolution;
import com.cobblemon.mod.common.api.storage.party.PartyPosition;
import com.cobblemon.mod.common.api.storage.party.PlayerPartyStore;
import com.cobblemon.mod.common.api.storage.pc.PCBox;
import com.cobblemon.mod.common.api.storage.pc.PCPosition;
import com.cobblemon.mod.common.api.storage.pc.PCStore;
import com.cobblemon.mod.common.battles.ActiveBattlePokemon;
import com.cobblemon.mod.common.battles.BattleBuilder;
import com.cobblemon.mod.common.battles.BattleRegistry;
import com.cobblemon.mod.common.battles.BattleStartResult;
import com.cobblemon.mod.common.battles.FleeAttemptActionResponse;
import com.cobblemon.mod.common.battles.InBattleMove;
import com.cobblemon.mod.common.battles.MoveActionResponse;
import com.cobblemon.mod.common.battles.ShowdownActionRequest;
import com.cobblemon.mod.common.battles.ShowdownMoveset;
import com.cobblemon.mod.common.battles.SwitchActionResponse;
import com.cobblemon.mod.common.battles.pokemon.BattlePokemon;
import com.cobblemon.mod.common.block.entity.HealingMachineBlockEntity;
import com.cobblemon.mod.common.entity.pokemon.PokemonEntity;
import com.cobblemon.mod.common.item.PokeBallItem;
import com.cobblemon.mod.common.net.messages.server.SendOutPokemonPacket;
import com.cobblemon.mod.common.net.messages.server.battle.BattleSelectActionsPacket;
import com.cobblemon.mod.common.net.serverhandling.battle.BattleSelectActionsHandler;
import com.cobblemon.mod.common.net.serverhandling.storage.SendOutPokemonHandler;
import com.cobblemon.mod.common.pokemon.Pokemon;
import com.cobblemon.mod.common.pokemon.evolution.variants.ItemInteractionEvolution;
import com.dwinovo.numen.agent.script.ApiError;
import com.dwinovo.numen.agent.script.ErrorKind;
import com.dwinovo.numen.entity.NumenPlayer;
import com.dwinovo.numen.sdk.Fn;
import com.dwinovo.numen.sdk.Positional;
import com.dwinovo.numen.sdk.ServerCall;
import kotlin.Unit;
import net.minecraft.class_1271;
import net.minecraft.class_1297;
import net.minecraft.class_1661;
import net.minecraft.class_1792;
import net.minecraft.class_1799;
import net.minecraft.class_243;
import net.minecraft.class_3218;
import net.minecraft.server.MinecraftServer;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicReference;

public final class CobbleApi {
    private CobbleApi() {}

    // ---------------- Record DTOs ----------------

    public record PartySlotInfo(
        int slot,
        String uuid,
        String species,
        String displayName,
        int level,
        int hp,
        int maxHp,
        boolean fainted,
        boolean shiny,
        String gender,
        String status,
        List<String> types,
        String heldItem,
        boolean sentOut,
        boolean canEvolve,
        List<String> moves
    ) {}

    public record PartyResult(int occupied, int pokeballs, List<PartySlotInfo> party) {}

    public record BoxArgs(@Positional Optional<Integer> box) {}

    public record PcSlotInfo(int slot, String species, String displayName, int level, boolean shiny, List<String> types) {}

    public record PcResult(int box, int totalBoxes, List<PcSlotInfo> pokemon) {}

    public record PcSwapArgs(int partySlot, int box, int boxSlot) {}

    public record SlotArgs(@Positional Optional<Integer> slot) {}

    public record ActionOutcome(boolean ok, String message) {}

    public record ScanArgs(@Positional Optional<Double> radius) {}

    public record WildInfo(
        int entityId,
        String species,
        String displayName,
        int level,
        List<String> types,
        boolean shiny,
        boolean legendary,
        boolean wild,
        boolean inBattle,
        double distance,
        int x,
        int y,
        int z
    ) {}

    public record ScanResult(int count, List<WildInfo> pokemon) {}

    public record EntityArgs(int entityId) {}

    public record ThrowBallArgs(Optional<Integer> entityId, Optional<String> ball) {}

    public record BattleMoveInfo(int index, String id, String name, int pp, int maxPp, boolean disabled) {}

    public record BattleMonSummary(
        String species,
        String displayName,
        int level,
        int hp,
        int maxHp,
        boolean shiny,
        List<String> types,
        int entityId
    ) {}

    public record BattleStatusResult(
        boolean inBattle,
        int turn,
        boolean isWildBattle,
        boolean mustChoose,
        boolean forceSwitch,
        List<BattleMonSummary> selfActive,
        List<BattleMonSummary> foes,
        List<BattleMoveInfo> availableMoves,
        List<String> recentLog
    ) {}

    public record BattleMoveArgs(String move) {}

    public record BattleSwitchArgs(int partySlot) {}

    public record UseItemArgs(int partySlot, String item, Optional<Boolean> asHeld) {}

    public record EvolveArgs(int partySlot, @Positional Optional<String> evolutionId) {}

    public record ItemInfoArgs(String item) {}

    public record ItemInfoResult(
        boolean found,
        String itemId,
        String displayName,
        String modId,
        String category,
        boolean isPokeBall,
        boolean isPokemonUsable,
        int countInInventory,
        String hint
    ) {}

    public record NotifyQqArgs(String text) {}

    public record OwnerTargetResult(
        boolean found,
        String kind,
        String label,
        int entityId,
        String blockId,
        int x,
        int y,
        int z,
        double distance
    ) {}

    // ---------------- @Fn Lua APIs ----------------

    @Fn("Inspect your current 6-slot Cobblemon party (species, level, HP, types, shiny, held item, moves, evolution readiness, sent-out status).")
    public static PartyResult party(ServerCall call) {
        NumenPlayer her = call.her();
        PlayerPartyStore store = Cobblemon.INSTANCE.getStorage().getParty(her);
        List<PartySlotInfo> list = new ArrayList<>();
        for (int i = 0; i < 6; i++) {
            Pokemon p = store.get(i);
            if (p == null) continue;
            List<String> moves = new ArrayList<>();
            for (Move m : p.getMoveSet().getMoves()) {
                moves.add(CobbleHelpers.describeMove(m));
            }
            String st = p.getStatus() != null ? p.getStatus().getStatus().getShowdownName() : "none";
            String held = CobbleHelpers.stackIdOf(p.heldItem());
            list.add(new PartySlotInfo(
                i + 1,
                p.getUuid().toString(),
                p.getSpecies().getName(),
                CobbleHelpers.speciesDisplay(p),
                p.getLevel(),
                p.getCurrentHealth(),
                p.getMaxHealth(),
                p.isFainted(),
                p.getShiny(),
                p.getGender().name(),
                st,
                CobbleHelpers.typesOf(p),
                held,
                p.getEntity() != null,
                CobbleHelpers.hasPendingEvolution(p),
                moves
            ));
        }
        return new PartyResult(store.occupied(), CobbleHelpers.countPokeBalls(her), list);
    }

    @Fn("Inspect one box (1-based) of your Cobblemon PC storage.")
    public static PcResult pc(ServerCall call, BoxArgs args) {
        NumenPlayer her = call.her();
        PCStore pc = Cobblemon.INSTANCE.getStorage().getPC(her);
        int totalBoxes = pc.getBoxes().size();
        int boxNum = args.box().orElse(1);
        if (boxNum < 1 || boxNum > totalBoxes) {
            throw new ApiError(ErrorKind.BAD_ARGUMENT, "box must be 1.." + totalBoxes, "Pass box=1.." + totalBoxes);
        }
        PCBox box = pc.getBoxes().get(boxNum - 1);
        List<PcSlotInfo> mons = new ArrayList<>();
        for (int s = 0; s < 30; s++) {
            Pokemon p = box.get(s);
            if (p == null) continue;
            mons.add(new PcSlotInfo(
                s + 1,
                p.getSpecies().getName(),
                CobbleHelpers.speciesDisplay(p),
                p.getLevel(),
                p.getShiny(),
                CobbleHelpers.typesOf(p)
            ));
        }
        return new PcResult(boxNum, totalBoxes, mons);
    }

    @Fn("Swap a Pokémon between your party (party_slot 1..6) and your PC box (box 1..N, box_slot 1..30).")
    public static ActionOutcome pc_swap(ServerCall call, PcSwapArgs args) {
        NumenPlayer her = call.her();
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        PCStore pc = Cobblemon.INSTANCE.getStorage().getPC(her);
        int pIdx = args.partySlot() - 1;
        int bIdx = args.box() - 1;
        int sIdx = args.boxSlot() - 1;
        if (pIdx < 0 || pIdx >= 6) {
            throw new ApiError(ErrorKind.BAD_ARGUMENT, "party_slot must be 1..6", "Use 1..6");
        }
        if (bIdx < 0 || bIdx >= pc.getBoxes().size() || sIdx < 0 || sIdx >= 30) {
            throw new ApiError(ErrorKind.BAD_ARGUMENT, "Invalid box/box_slot", "Check cobble.mon.pc() first");
        }
        PartyPosition pPos = new PartyPosition(pIdx);
        PCPosition pcPos = new PCPosition(bIdx, sIdx);
        Pokemon partyMon = party.get(pPos);
        Pokemon pcMon = pc.get(pcPos);
        if (partyMon == null && pcMon == null) {
            return new ActionOutcome(false, "Both slots are empty.");
        }
        if (partyMon != null && partyMon.getEntity() != null) {
            partyMon.recall();
        }
        party.remove(pPos);
        pc.remove(pcPos);
        if (pcMon != null) party.set(pPos, pcMon);
        if (partyMon != null) pc.set(pcPos, partyMon);
        return new ActionOutcome(true, "Swapped party #" + args.partySlot() + " with PC box " + args.box() + " slot " + args.boxSlot() + ".");
    }

    @Fn("Send out a Pokémon from your party slot (1..6) into the world (equivalent to pressing R).")
    public static ActionOutcome send_out(ServerCall call, SlotArgs args) {
        NumenPlayer her = call.her();
        int slot1 = args.slot().orElse(1);
        if (slot1 < 1 || slot1 > 6) {
            throw new ApiError(ErrorKind.BAD_ARGUMENT, "slot must be 1..6", "Use slot=1..6");
        }
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        Pokemon p = party.get(slot1 - 1);
        if (p == null) {
            return new ActionOutcome(false, "Party slot #" + slot1 + " is empty.");
        }
        if (p.isFainted()) {
            return new ActionOutcome(false, CobbleHelpers.speciesDisplay(p) + " is fainted; heal it first.");
        }
        if (p.getEntity() != null) {
            return new ActionOutcome(true, CobbleHelpers.speciesDisplay(p) + " is already sent out.");
        }
        MinecraftServer server = her.method_5682();
        try {
            SendOutPokemonHandler.INSTANCE.handle(new SendOutPokemonPacket(slot1 - 1), server, her);
        } catch (Throwable ignored) {
            // Fallback direct sendOut near her position
            class_3218 lvl = her.method_51469();
            class_243 pos = her.method_19538().method_1019(new class_243(1.5, 0.2, 1.5));
            p.sendOut(lvl, pos, null, null);
        }
        return new ActionOutcome(true, "Sent out #" + slot1 + " " + CobbleHelpers.speciesDisplay(p) + " (Lv" + p.getLevel() + ").");
    }

    @Fn("Recall a sent-out Pokémon from party slot (1..6), or omit slot to recall all your sent-out Pokémon.")
    public static ActionOutcome recall(ServerCall call, SlotArgs args) {
        NumenPlayer her = call.her();
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        if (args.slot().isPresent()) {
            int slot1 = args.slot().get();
            if (slot1 < 1 || slot1 > 6) {
                throw new ApiError(ErrorKind.BAD_ARGUMENT, "slot must be 1..6", "Use 1..6");
            }
            Pokemon p = party.get(slot1 - 1);
            if (p == null) return new ActionOutcome(false, "Slot #" + slot1 + " is empty.");
            p.recall();
            return new ActionOutcome(true, "Recalled #" + slot1 + " " + CobbleHelpers.speciesDisplay(p) + ".");
        }
        int n = 0;
        for (int i = 0; i < 6; i++) {
            Pokemon p = party.get(i);
            if (p != null && p.getEntity() != null) {
                p.recall();
                n++;
            }
        }
        return new ActionOutcome(true, "Recalled " + n + " Pokémon.");
    }

    @Fn("Scan nearby Pokémon entities (default radius=48, max 80). Shinies and Legendaries are listed first.")
    public static ScanResult scan_wild(ServerCall call, ScanArgs args) {
        NumenPlayer her = call.her();
        double radius = Math.max(4.0, Math.min(80.0, args.radius().orElse(48.0)));
        List<PokemonEntity> entities = CobbleHelpers.findNearbyPokemon(her, radius);
        List<WildInfo> out = new ArrayList<>();
        class_243 myPos = her.method_19538();
        for (PokemonEntity pe : entities) {
            if (out.size() >= 25) break;
            Pokemon wp = pe.getPokemon();
            class_243 ep = pe.method_19538();
            double dist = Math.round(ep.method_1022(myPos) * 10.0) / 10.0;
            out.add(new WildInfo(
                pe.method_5628(),
                wp.getSpecies().getName(),
                CobbleHelpers.speciesDisplay(wp),
                wp.getLevel(),
                CobbleHelpers.typesOf(wp),
                wp.getShiny(),
                wp.isLegendary() || wp.isMythical() || wp.isUltraBeast(),
                wp.isWild(),
                pe.getBattle() != null,
                dist,
                (int) Math.floor(ep.field_1352),
                (int) Math.floor(ep.field_1351),
                (int) Math.floor(ep.field_1350)
            ));
        }
        return new ScanResult(out.size(), out);
    }

    @Fn("Start a real turn-based Cobblemon wild battle against a nearby wild Pokémon by entity_id (from scan_wild).")
    public static ActionOutcome battle_wild(ServerCall call, EntityArgs args) {
        NumenPlayer her = call.her();
        PokemonBattle existing = BattleRegistry.getBattleByParticipatingPlayer(her);
        if (existing != null && !existing.getEnded()) {
            return new ActionOutcome(false, "Already in an active battle (turn " + existing.getTurn() + "). Call cobble.mon.battle_status().");
        }
        class_1297 ent = her.method_51469().method_8469(args.entityId());
        if (!(ent instanceof PokemonEntity target) || !target.method_5805()) {
            return new ActionOutcome(false, "Wild Pokémon entity_id=" + args.entityId() + " not found or despawned.");
        }
        if (!target.getPokemon().isWild()) {
            return new ActionOutcome(false, "Target is owned by a player, not wild.");
        }
        double dist = target.method_19538().method_1022(her.method_19538());
        if (dist > 28.0) {
            return new ActionOutcome(false, "Target is " + Math.round(dist) + " blocks away; move within 16 blocks first.");
        }
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        Pokemon lead = null;
        for (int i = 0; i < 6; i++) {
            Pokemon p = party.get(i);
            if (p != null && !p.isFainted()) {
                lead = p;
                break;
            }
        }
        if (lead == null) {
            return new ActionOutcome(false, "You have no healthy Pokémon in your party! Heal or catch one with throw_ball first.");
        }
        BattleStartResult res = BattleBuilder.INSTANCE.pve(her, target);
        AtomicReference<String> msg = new AtomicReference<>("Started wild battle vs " + CobbleHelpers.speciesDisplay(target.getPokemon()) + " Lv" + target.getPokemon().getLevel() + ".");
        AtomicReference<Boolean> ok = new AtomicReference<>(true);
        res.ifErrored(err -> {
            ok.set(false);
            msg.set("Failed to start battle: " + err.toString());
            return Unit.INSTANCE;
        });
        return new ActionOutcome(ok.get(), msg.get());
    }

    @Fn("Inspect your current Cobblemon battle (turn, must_choose, active self/foe HP, moves 1..4 with PP, recent battle log).")
    public static BattleStatusResult battle_status(ServerCall call) {
        NumenPlayer her = call.her();
        PokemonBattle battle = BattleRegistry.getBattleByParticipatingPlayer(her);
        if (battle == null || battle.getEnded()) {
            return new BattleStatusResult(false, 0, false, false, false, List.of(), List.of(), List.of(), List.of());
        }
        BattleActor selfActor = battle.getActor(her);
        List<BattleMonSummary> selfList = new ArrayList<>();
        List<BattleMonSummary> foeList = new ArrayList<>();
        for (BattleActor actor : battle.getActors()) {
            boolean isSelf = selfActor != null && actor == selfActor;
            for (ActiveBattlePokemon abp : actor.getActivePokemon()) {
                BattlePokemon bp = abp.getBattlePokemon();
                if (bp == null) continue;
                Pokemon ep = bp.getEffectedPokemon();
                PokemonEntity ent = bp.getEntity();
                BattleMonSummary s = new BattleMonSummary(
                    ep.getSpecies().getName(),
                    CobbleHelpers.speciesDisplay(ep),
                    ep.getLevel(),
                    bp.getHealth(),
                    bp.getMaxHealth(),
                    ep.getShiny(),
                    CobbleHelpers.typesOf(ep),
                    ent != null ? ent.method_5628() : -1
                );
                if (isSelf) selfList.add(s); else foeList.add(s);
            }
        }
        boolean mustChoose = selfActor != null && selfActor.getMustChoose();
        boolean forceSwitch = false;
        List<BattleMoveInfo> moveInfos = new ArrayList<>();
        if (selfActor != null && selfActor.getRequest() != null) {
            ShowdownActionRequest req = selfActor.getRequest();
            if (req.getForceSwitch() != null && !req.getForceSwitch().isEmpty()) {
                forceSwitch = Boolean.TRUE.equals(req.getForceSwitch().get(0));
            }
            if (req.getActive() != null && !req.getActive().isEmpty()) {
                ShowdownMoveset ms = req.getActive().get(0);
                if (ms != null && ms.getMoves() != null) {
                    int idx = 1;
                    for (InBattleMove m : ms.getMoves()) {
                        moveInfos.add(new BattleMoveInfo(
                            idx++,
                            m.getId() != null ? m.getId() : "",
                            m.getMove() != null ? m.getMove() : "",
                            m.getPp(),
                            m.getMaxpp(),
                            m.getDisabled() || !m.canBeUsed()
                        ));
                    }
                }
            }
        }
        List<String> fullLog = battle.getBattleLog();
        int from = Math.max(0, fullLog.size() - 8);
        List<String> tail = new ArrayList<>(fullLog.subList(from, fullLog.size()));
        return new BattleStatusResult(true, battle.getTurn(), battle.isPvW(), mustChoose, forceSwitch, selfList, foeList, moveInfos, tail);
    }

    @Fn("Choose a move in your active Cobblemon battle. Pass move index '1'..'4' or move id like 'thunderbolt'.")
    public static ActionOutcome battle_move(ServerCall call, BattleMoveArgs args) {
        NumenPlayer her = call.her();
        PokemonBattle battle = BattleRegistry.getBattleByParticipatingPlayer(her);
        if (battle == null || battle.getEnded()) {
            return new ActionOutcome(false, "Not currently in a battle.");
        }
        BattleActor selfActor = battle.getActor(her);
        if (selfActor == null || !selfActor.getMustChoose() || selfActor.getRequest() == null) {
            return new ActionOutcome(false, "Not waiting for your choice right now (wait 1-2s and check battle_status).");
        }
        ShowdownActionRequest req = selfActor.getRequest();
        if (req.getActive() == null || req.getActive().isEmpty() || req.getActive().get(0) == null) {
            return new ActionOutcome(false, "Must switch Pokémon (no active moveset); call cobble.mon.battle_switch().");
        }
        List<InBattleMove> moves = req.getActive().get(0).getMoves();
        if (moves == null || moves.isEmpty()) {
            return new ActionOutcome(false, "No moves available.");
        }
        String q = args.move().trim().toLowerCase(Locale.ROOT);
        InBattleMove chosen = null;
        try {
            int idx = Integer.parseInt(q);
            if (idx >= 1 && idx <= moves.size()) {
                chosen = moves.get(idx - 1);
            }
        } catch (NumberFormatException ignored) {
            for (InBattleMove m : moves) {
                String id = m.getId() != null ? m.getId().toLowerCase(Locale.ROOT) : "";
                String nm = m.getMove() != null ? m.getMove().toLowerCase(Locale.ROOT) : "";
                if (id.equals(q) || nm.equals(q) || id.contains(q)) {
                    chosen = m;
                    break;
                }
            }
        }
        if (chosen == null) {
            return new ActionOutcome(false, "Move '" + args.move() + "' not found; check cobble.mon.battle_status().");
        }
        if (chosen.getDisabled() || !chosen.canBeUsed()) {
            return new ActionOutcome(false, "Move '" + chosen.getMove() + "' is disabled or out of PP.");
        }
        // Determine target PNX if single-target move
        String targetPnx = null;
        try {
            ActiveBattlePokemon activeSelf = selfActor.getActivePokemon().get(0);
            var targets = chosen.getTargets(activeSelf);
            if (targets != null && !targets.isEmpty()) {
                targetPnx = targets.get(0).getPNX();
            }
        } catch (Throwable ignored) {}
        MoveActionResponse resp = new MoveActionResponse(chosen.getId(), targetPnx, null);
        BattleSelectActionsHandler.INSTANCE.handle(
            new BattleSelectActionsPacket(battle.getBattleId(), List.of(resp)),
            her.method_5682(),
            her
        );
        return new ActionOutcome(true, "Submitted move: " + chosen.getMove() + " (" + chosen.getId() + "). Wait 2s then check battle_status().");
    }

    @Fn("Switch to party slot (1..6) during an active Cobblemon battle.")
    public static ActionOutcome battle_switch(ServerCall call, BattleSwitchArgs args) {
        NumenPlayer her = call.her();
        PokemonBattle battle = BattleRegistry.getBattleByParticipatingPlayer(her);
        if (battle == null || battle.getEnded()) {
            return new ActionOutcome(false, "Not in a battle.");
        }
        BattleActor selfActor = battle.getActor(her);
        if (selfActor == null || !selfActor.getMustChoose()) {
            return new ActionOutcome(false, "Not waiting for your action.");
        }
        int slot1 = args.partySlot();
        if (slot1 < 1 || slot1 > 6) {
            throw new ApiError(ErrorKind.BAD_ARGUMENT, "party_slot must be 1..6", "Use 1..6");
        }
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        Pokemon p = party.get(slot1 - 1);
        if (p == null || p.isFainted()) {
            return new ActionOutcome(false, "Party slot #" + slot1 + " is empty or fainted.");
        }
        SwitchActionResponse resp = new SwitchActionResponse(p.getUuid());
        BattleSelectActionsHandler.INSTANCE.handle(
            new BattleSelectActionsPacket(battle.getBattleId(), List.of(resp)),
            her.method_5682(),
            her
        );
        return new ActionOutcome(true, "Switched to #" + slot1 + " " + CobbleHelpers.speciesDisplay(p) + ".");
    }

    @Fn("Flee from an active wild Pokémon battle.")
    public static ActionOutcome battle_flee(ServerCall call) {
        NumenPlayer her = call.her();
        PokemonBattle battle = BattleRegistry.getBattleByParticipatingPlayer(her);
        if (battle == null || battle.getEnded()) {
            return new ActionOutcome(false, "Not in a battle.");
        }
        if (!battle.isPvW()) {
            return new ActionOutcome(false, "Cannot flee from a trainer/PvP battle.");
        }
        BattleSelectActionsHandler.INSTANCE.handle(
            new BattleSelectActionsPacket(battle.getBattleId(), List.of(new FleeAttemptActionResponse())),
            her.method_5682(),
            her
        );
        return new ActionOutcome(true, "Attempted to flee from wild battle.");
    }

    @Fn("Throw a Pokéball from your inventory directly at a wild Pokémon (works both in-battle and out-of-battle!). Omit entity_id in battle to target the active wild foe; omit ball to auto-pick best non-Master ball.")
    public static ActionOutcome throw_ball(ServerCall call, ThrowBallArgs args) {
        NumenPlayer her = call.her();
        PokemonEntity target = null;
        if (args.entityId().isPresent()) {
            class_1297 ent = her.method_51469().method_8469(args.entityId().get());
            if (ent instanceof PokemonEntity pe && pe.method_5805()) {
                target = pe;
            }
        } else {
            // If in wild battle, auto-pick opponent wild entity!
            PokemonBattle battle = BattleRegistry.getBattleByParticipatingPlayer(her);
            if (battle != null && !battle.getEnded() && battle.isPvW()) {
                BattleActor selfActor = battle.getActor(her);
                for (BattleActor actor : battle.getActors()) {
                    if (selfActor != null && actor == selfActor) continue;
                    for (ActiveBattlePokemon abp : actor.getActivePokemon()) {
                        BattlePokemon bp = abp.getBattlePokemon();
                        if (bp != null && bp.getEntity() != null) {
                            target = bp.getEntity();
                            break;
                        }
                    }
                }
            }
        }
        if (target == null) {
            return new ActionOutcome(false, "No target wild Pokémon found. Pass entity_id from cobble.mon.scan_wild().");
        }
        if (!target.getPokemon().isWild()) {
            return new ActionOutcome(false, "Cannot catch a player-owned Pokémon.");
        }
        double dist = target.method_19538().method_1022(her.method_19538());
        if (dist > 32.0) {
            return new ActionOutcome(false, "Target is " + Math.round(dist) + " blocks away; move closer (<= 16 blocks) first.");
        }
        int invSlot = CobbleHelpers.findBestPokeBallSlot(her, args.ball().orElse(null));
        if (invSlot < 0) {
            return new ActionOutcome(false, "No matching Pokéball found in your inventory!");
        }
        class_1799 stack = her.method_31548().method_5438(invSlot);
        String ballId = CobbleHelpers.stackIdOf(stack);
        boolean thrown = CobbleHelpers.throwAimedPokeBall(her, target, invSlot);
        if (!thrown) {
            return new ActionOutcome(false, "Failed to throw " + ballId + ".");
        }
        return new ActionOutcome(true, "Threw " + ballId + " directly at " + CobbleHelpers.speciesDisplay(target.getPokemon()) + " (Lv" + target.getPokemon().getLevel() + "). Wait 3-4s then check party()/battle_status()!");
    }

    @Fn("Use a Cobblemon item from your inventory on party slot (1..6): candies, potions, revives, evolution stones/items, mints, vitamins, or equip as held item (as_held=true).")
    public static ActionOutcome use_item(ServerCall call, UseItemArgs args) {
        NumenPlayer her = call.her();
        int slot1 = args.partySlot();
        if (slot1 < 1 || slot1 > 6) {
            throw new ApiError(ErrorKind.BAD_ARGUMENT, "party_slot must be 1..6", "Use 1..6");
        }
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        Pokemon pokemon = party.get(slot1 - 1);
        if (pokemon == null) {
            return new ActionOutcome(false, "Party slot #" + slot1 + " is empty.");
        }
        int invSlot = CobbleHelpers.findInventorySlot(her, args.item());
        if (invSlot < 0) {
            return new ActionOutcome(false, "Item '" + args.item() + "' not found in your inventory.");
        }
        class_1661 inv = her.method_31548();
        class_1799 stack = inv.method_5438(invSlot);
        String itemId = CobbleHelpers.stackIdOf(stack);
        class_1792 item = stack.method_7909();

        // 1. Explicit held item mode
        if (Boolean.TRUE.equals(args.asHeld().orElse(false))) {
            class_1799 one = stack.method_7972();
            one.method_7939(1);
            stack.method_7934(1);
            class_1799 prev = pokemon.swapHeldItem(one, true, true);
            if (prev != null && !prev.method_7960()) {
                inv.method_7394(prev);
            }
            return new ActionOutcome(true, "Gave " + itemId + " as held item to #" + slot1 + " " + CobbleHelpers.speciesDisplay(pokemon) + ".");
        }

        // 2. Cobblemon PokemonSelectingItem (Exp Candy, Rare Candy, Potions, Revives, Mints, Vitamins, etc.)
        if (item instanceof PokemonSelectingItem selecting) {
            if (!selecting.canUseOnPokemon(stack, pokemon)) {
                return new ActionOutcome(false, itemId + " cannot be used on " + CobbleHelpers.speciesDisplay(pokemon) + " right now (e.g., already full HP or max level).");
            }
            class_1271<class_1799> res = selecting.applyToPokemon(her, stack, pokemon);
            boolean ok = res != null && res.method_5467().method_23665();
            if (ok) {
                return new ActionOutcome(true, "Used " + itemId + " on #" + slot1 + " " + CobbleHelpers.speciesDisplay(pokemon)
                    + " (now Lv" + pokemon.getLevel() + ", HP " + pokemon.getCurrentHealth() + "/" + pokemon.getMaxHealth() + ").");
            }
            return new ActionOutcome(false, "Item " + itemId + " had no effect on " + CobbleHelpers.speciesDisplay(pokemon) + ".");
        }

        // 3. ItemInteractionEvolution (Fire Stone, Water Stone, Linking Cord, etc.)
        ItemInteractionEvolution.ItemInteractionContext ctx = new ItemInteractionEvolution.ItemInteractionContext(stack, her.method_37908());
        for (Evolution evo : pokemon.getEvolutions()) {
            if (evo instanceof ItemInteractionEvolution itemEvo) {
                if (itemEvo.testContext(pokemon, ctx) && itemEvo.attemptEvolution(pokemon, ctx)) {
                    stack.method_7934(1);
                    return new ActionOutcome(true, "Used " + itemId + " and triggered evolution of #" + slot1 + " -> now " + CobbleHelpers.speciesDisplay(pokemon) + "!");
                }
            }
        }

        return new ActionOutcome(false, "Item " + itemId + " is not a direct Cobblemon consumable/evolution item for " + CobbleHelpers.speciesDisplay(pokemon)
            + ". Pass as_held=true if you want to give it as a held item, or check cobble.mon.item_info().");
    }

    @Fn("Trigger a pending evolution on party slot (1..6) when can_evolve is true.")
    public static ActionOutcome evolve(ServerCall call, EvolveArgs args) {
        NumenPlayer her = call.her();
        int slot1 = args.partySlot();
        if (slot1 < 1 || slot1 > 6) {
            throw new ApiError(ErrorKind.BAD_ARGUMENT, "party_slot must be 1..6", "Use 1..6");
        }
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        Pokemon pokemon = party.get(slot1 - 1);
        if (pokemon == null) return new ActionOutcome(false, "Slot #" + slot1 + " is empty.");
        var controller = pokemon.getEvolutionProxy().server();
        Evolution chosen = null;
        String wanted = args.evolutionId().orElse("").trim().toLowerCase(Locale.ROOT);
        for (Evolution evo : controller) {
            if (wanted.isEmpty() || evo.getId().toLowerCase(Locale.ROOT).contains(wanted)) {
                chosen = evo;
                break;
            }
        }
        if (chosen == null) {
            return new ActionOutcome(false, CobbleHelpers.speciesDisplay(pokemon) + " has no ready evolution right now.");
        }
        String before = CobbleHelpers.speciesDisplay(pokemon);
        controller.start(chosen);
        return new ActionOutcome(true, "Evolved #" + slot1 + " " + before + " (" + chosen.getId() + ") -> " + CobbleHelpers.speciesDisplay(pokemon) + "!");
    }

    @Fn("Heal your entire Pokémon party using a nearby Cobblemon Healing Machine (within 10 blocks).")
    public static ActionOutcome heal(ServerCall call) {
        NumenPlayer her = call.her();
        HealingMachineBlockEntity hm = CobbleHelpers.findNearestHealingMachine(her, 10);
        if (hm == null) {
            return new ActionOutcome(false, "No cobblemon:healing_machine found within 10 blocks. Move closer to a Healing Machine first.");
        }
        PlayerPartyStore party = Cobblemon.INSTANCE.getStorage().getParty(her);
        if (party.isEmpty()) {
            return new ActionOutcome(false, "Your party is empty.");
        }
        if (hm.isInUse()) {
            return new ActionOutcome(false, "Healing Machine is currently in use; wait a few seconds.");
        }
        if (hm.canHeal(party)) {
            hm.activate(her.method_5667(), party);
            return new ActionOutcome(true, "Activated Healing Machine! Your party is being healed to full HP & PP.");
        }
        // If charge is low or party is already near-full, check if already full health
        boolean needsHeal = false;
        for (int i = 0; i < 6; i++) {
            Pokemon p = party.get(i);
            if (p != null && !p.isFullHealth()) { needsHeal = true; break; }
        }
        if (!needsHeal) {
            return new ActionOutcome(true, "Your party is already at full health!");
        }
        return new ActionOutcome(false, "Healing Machine needs more charge (" + Math.round(hm.getHealingCharge() * 100) + "%); wait a moment for it to recharge.");
    }

    @Fn("Inspect any Minecraft, Cobblemon, or modpack item by id or partial name (returns localized name, mod source, category, inventory count, and Cobblemon usage hint).")
    public static ItemInfoResult item_info(ServerCall call, ItemInfoArgs args) {
        NumenPlayer her = call.her();
        class_1792 item = CobbleHelpers.resolveItem(args.item());
        if (item == null) {
            return new ItemInfoResult(false, "", "", "", "unknown", false, false, 0, "Item not found in registry. Try fish.look.item() or pass exact modid:item_id.");
        }
        String id = CobbleHelpers.itemIdOf(item);
        String modId = id.contains(":") ? id.substring(0, id.indexOf(':')) : "minecraft";
        String displayName = item.method_7848().getString();
        boolean isBall = item instanceof PokeBallItem;
        boolean isUsable = item instanceof PokemonSelectingItem;

        // Count in inventory
        int invCount = 0;
        class_1661 inv = her.method_31548();
        for (int i = 0; i < inv.method_5439(); i++) {
            class_1799 st = inv.method_5438(i);
            if (st != null && !st.method_7960() && st.method_7909() == item) {
                invCount += st.method_7947();
            }
        }

        String lower = id.toLowerCase(Locale.ROOT);
        String category;
        String hint;
        if (isBall) {
            category = "pokeball";
            hint = "Pokéball: use cobble.mon.throw_ball({entity_id=..., ball=\"" + id + "\"}) in or out of battle.";
        } else if (lower.contains("candy")) {
            category = "candy";
            hint = "Level/EXP candy: use cobble.mon.use_item({party_slot=1, item=\"" + id + "\"}) to train a party Pokémon.";
        } else if (lower.contains("stone") || lower.contains("linking_cord") || lower.contains("armor") || lower.contains("apple") || lower.contains("pot")) {
            category = "evolution_item";
            hint = "Possible evolution item: use cobble.mon.use_item({party_slot=1, item=\"" + id + "\"}) on a compatible Pokémon, or check fish.look.uses(\"" + id + "\").";
        } else if (lower.contains("mint")) {
            category = "mint";
            hint = "Nature Mint: use cobble.mon.use_item({party_slot=1, item=\"" + id + "\"}) to change effective stat nature.";
        } else if (lower.contains("potion") || lower.contains("revive") || lower.contains("ether") || lower.contains("elixir") || lower.contains("heal")) {
            category = "medicine";
            hint = "Healing medicine: use cobble.mon.use_item({party_slot=1, item=\"" + id + "\"}) to restore HP/status/PP.";
        } else if (isUsable) {
            category = "cobblemon_consumable";
            hint = "Directly usable on a party Pokémon via cobble.mon.use_item({party_slot=1, item=\"" + id + "\"}).";
        } else if (lower.contains("apricorn")) {
            category = "apricorn";
            hint = "Apricorn crafting material for Pokéballs. Use fish.look.uses(\"" + id + "\") for exact ball recipes.";
        } else if (modId.contains("legendary") || lower.contains("relic") || lower.contains("monument") || lower.contains("shinycookie")) {
            category = "rare_special_mod_item";
            hint = "Rare modded special item (" + modId + "). Ask XiaoYe before consuming; use fish.look.item(\"" + id + "\") & fish.look.uses(\"" + id + "\") for details.";
        } else {
            category = "mod_item";
            hint = "Mod item from '" + modId + "'. Combine with fish.look.item(\"" + id + "\"), fish.look.recipes(), and fish.look.uses() to inspect crafting and behavior.";
        }

        return new ItemInfoResult(true, id, displayName, modId, category, isBall, isUsable, invCount, hint);
    }

    @Fn("Send a short proactive notification to your owner XiaoYe on QQ (e.g., spotted a Shiny/Legendary, caught a new Pokémon, or finished a QQ order).")
    public static ActionOutcome notify_qq(ServerCall call, NotifyQqArgs args) {
        NumenPlayer her = call.her();
        String text = args.text() == null ? "" : args.text().trim();
        if (text.isEmpty()) {
            return new ActionOutcome(false, "text cannot be empty.");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("type", "companion_notify");
        payload.put("companion", her.method_5477().getString());
        payload.put("text", text);
        payload.put("x", Math.round(her.method_23317()));
        payload.put("y", Math.round(her.method_23318()));
        payload.put("z", Math.round(her.method_23321()));
        RealtimeBridge.postEventAsync(payload);
        return new ActionOutcome(true, "Sent notification to QQ bridge.");
    }

    @Fn("Check what entity (Pokémon/mob/NPC up to 36 blocks) or block (up to 24 blocks) your owner is currently aiming their crosshair at.")
    public static OwnerTargetResult owner_target(ServerCall call) {
        CobbleHelpers.OwnerLookTarget t = CobbleHelpers.raycastOwnerTarget(call.her());
        if (t == null) {
            return new OwnerTargetResult(false, "none", "", -1, "", 0, 0, 0, 0.0);
        }
        return new OwnerTargetResult(true, t.kind(), t.label(), t.entityId(), t.blockId(), t.x(), t.y(), t.z(), t.distance());
    }

    @Fn("Find the nearest unoccupied bed near your owner (within 16 blocks) and lie down to sleep together with them.")
    public static ActionOutcome sleep_with_owner(ServerCall call) {
        NumenPlayer her = call.her();
        var owner = her.resolveOwnerPlayer();
        var center = owner != null && owner.method_37908() == her.method_37908() ? owner.method_24515() : her.method_24515();
        var freeBed = CobbleHelpers.findNearestFreeBedHead(her.method_37908(), center, 16);
        if (freeBed == null) {
            return new ActionOutcome(false, "No unoccupied bed found within 16 blocks. Ask owner to place a second bed nearby (with 1 bed, owner can still skip night alone).");
        }
        double dist = Math.sqrt(her.method_24515().method_10262(freeBed));
        if (dist > 4.5) {
            return new ActionOutcome(false, "Free bed is at (" + freeBed.method_10263() + "," + freeBed.method_10264() + "," + freeBed.method_10260()
                + "), " + Math.round(dist) + " blocks away. Walk there with numen.move.to first, then call sleep_with_owner() or numen.use.sleep.");
        }
        var res = her.method_7269(freeBed);
        if (res.right().isPresent()) {
            return new ActionOutcome(true, "Lied down in bed (" + freeBed.method_10263() + "," + freeBed.method_10264() + "," + freeBed.method_10260() + ") to sleep together with owner!");
        }
        return new ActionOutcome(false, "Could not sleep yet: " + res.left().map(Object::toString).orElse("unknown"));
    }
}
