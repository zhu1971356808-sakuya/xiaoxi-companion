package com.xiaoxi.cobblenumen.mixin;

import com.xiaoxi.cobblenumen.client.ChatSplitQueue;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

import java.util.UUID;

/**
 * Client-only Mixin on Numen's TurnPresenter (non-obfuscated mod class -> remap = false, zero refmap needed!).
 * Restores natural sentence-by-sentence chat & speech-bubble delivery (one crisp bubble at a time)
 * while leaving Numen's VoicePipeline TTS completely untouched.
 */
@Pseudo
@Mixin(targets = "com.dwinovo.numen.client.agent.TurnPresenter", remap = false)
public abstract class TurnPresenterSplitMixin {

    @Shadow
    @Final
    private UUID entityUuid;

    @Shadow
    private void spoke(String text) {
        throw new AbstractMethodError();
    }

    @Inject(method = "streamToChat", at = @At("HEAD"), cancellable = true, require = 0)
    private void xiaoxi$suppressMonolithicStream(CallbackInfo ci) {
        // Prevent a giant unsplit streaming block from flashing in chat right before split bubbles emit
        ci.cancel();
    }

    @Inject(method = "spoke", at = @At("HEAD"), cancellable = true, require = 0)
    private void xiaoxi$splitSpoke(String text, CallbackInfo ci) {
        try {
            if (ChatSplitQueue.isEmitting()) return;
            if (ChatSplitQueue.enqueue(this.entityUuid, text, this::spoke)) {
                ci.cancel();
            }
        } catch (Throwable ignored) {
            // Never break chat output if anything unexpected occurs
        }
    }

    @Inject(method = "tick", at = @At("TAIL"), require = 0)
    private void xiaoxi$drainSplitQueue(CallbackInfo ci) {
        try {
            ChatSplitQueue.tick(this.entityUuid, this::spoke);
        } catch (Throwable ignored) {}
    }

    @Inject(method = "beginTurn", at = @At("HEAD"), require = 0)
    private void xiaoxi$flushOnNewTurn(boolean ownerSpoke, CallbackInfo ci) {
        try {
            ChatSplitQueue.flush(this.entityUuid, this::spoke);
        } catch (Throwable ignored) {}
    }

    @Inject(method = "interruptVoice", at = @At("HEAD"), require = 0)
    private void xiaoxi$clearOnInterrupt(CallbackInfo ci) {
        try {
            ChatSplitQueue.clear(this.entityUuid);
        } catch (Throwable ignored) {}
    }
}
