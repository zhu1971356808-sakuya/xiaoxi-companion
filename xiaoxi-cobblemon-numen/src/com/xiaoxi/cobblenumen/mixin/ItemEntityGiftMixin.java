package com.xiaoxi.cobblenumen.mixin;

import com.dwinovo.numen.entity.NumenPlayer;
import com.xiaoxi.cobblenumen.CompanionPolish;
import net.minecraft.class_1297;
import net.minecraft.class_1542;
import net.minecraft.class_1657;
import net.minecraft.class_1799;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

import java.util.UUID;

/**
 * Detects when XiaoXi picks up an item thrown by her owner (Q-drop gift / food feeding!)
 * and triggers her happy / eating YSM animation + heart particles + companion reaction.
 * Targets production Fabric intermediary names directly with remap = false (zero refmap needed).
 */
@Mixin(value = class_1542.class, remap = false)
public abstract class ItemEntityGiftMixin {

    @Unique
    private int xiaoxi$beforeCount;

    @Unique
    private class_1799 xiaoxi$beforeStack;

    @Unique
    private UUID xiaoxi$throwerUuid;

    @Shadow
    public abstract class_1799 method_6983();

    @Inject(method = "method_5694", at = @At("HEAD"), require = 0)
    private void xiaoxi$beforePickup(class_1657 player, CallbackInfo ci) {
        try {
            class_1542 self = (class_1542) (Object) this;
            class_1297 owner = self.method_24921();
            this.xiaoxi$throwerUuid = (owner == null) ? null : owner.method_5667();
            if (player instanceof NumenPlayer && this.xiaoxi$throwerUuid != null && !this.xiaoxi$throwerUuid.equals(player.method_5667())) {
                this.xiaoxi$beforeStack = this.method_6983().method_7972();
                this.xiaoxi$beforeCount = this.xiaoxi$beforeStack.method_7947();
            } else {
                this.xiaoxi$beforeStack = null;
            }
        } catch (Throwable ignored) {
            this.xiaoxi$beforeStack = null;
        }
    }

    @Inject(method = "method_5694", at = @At("TAIL"), require = 0)
    private void xiaoxi$afterPickup(class_1657 player, CallbackInfo ci) {
        try {
            class_1799 prev = this.xiaoxi$beforeStack;
            if (prev == null || !(player instanceof NumenPlayer her)) return;
            this.xiaoxi$beforeStack = null;

            class_1542 self = (class_1542) (Object) this;
            int afterCount = self.method_31481() ? 0 : this.method_6983().method_7947();
            int picked = this.xiaoxi$beforeCount - afterCount;
            if (picked > 0) {
                CompanionPolish.onGiftReceived(her, this.xiaoxi$throwerUuid, prev, picked);
            }
        } catch (Throwable ignored) {}
    }
}
