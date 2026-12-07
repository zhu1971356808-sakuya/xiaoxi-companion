package com.xiaoxi.cobblenumen.client;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Consumer;

/**
 * Natural sentence-by-sentence chat & speech-bubble pacing queue for XiaoXi (client-side).
 * Splits long replies into crisp QQ-style messages (15-36 chars each, up to 6 bubbles) and emits
 * them with human typing/speaking cadence — ZERO truncation, ZERO dropped characters.
 */
public final class ChatSplitQueue {
    private static final int MIN_SPLIT_LEN = 20;
    private static final int SOFT_TARGET_LEN = 34;
    private static final int MAX_PIECES = 6;
    private static final long MIN_DELAY_MS = 700L;
    private static final long MAX_DELAY_MS = 2100L;

    private static final ThreadLocal<Boolean> EMITTING = ThreadLocal.withInitial(() -> Boolean.FALSE);
    private static final Map<UUID, QueueState> QUEUES = new ConcurrentHashMap<>();

    private static final class QueueState {
        final Deque<String> pending = new ArrayDeque<>();
        long nextDueMs = 0L;
    }

    private ChatSplitQueue() {}

    public static boolean isEmitting() {
        return Boolean.TRUE.equals(EMITTING.get());
    }

    private static void emitGuarded(String piece, Consumer<String> sink) {
        if (piece == null || piece.isBlank() || sink == null) return;
        EMITTING.set(Boolean.TRUE);
        try {
            sink.accept(piece);
        } finally {
            EMITTING.set(Boolean.FALSE);
        }
    }

    private static long delayFor(String emittedPiece) {
        int len = emittedPiece == null ? 0 : emittedPiece.codePointCount(0, emittedPiece.length());
        long ms = 620L + (long) len * 62L;
        return Math.max(MIN_DELAY_MS, Math.min(MAX_DELAY_MS, ms));
    }

    /**
     * Enqueues a companion reply. Returns true if it was split & handled (caller should cancel raw spoke).
     * Returns false if it's already a single short sentence (caller lets raw spoke run untouched).
     */
    public static boolean enqueue(UUID entityUuid, String fullText, Consumer<String> sink) {
        if (entityUuid == null || fullText == null) return false;
        String trimmed = fullText.trim();
        if (trimmed.length() < MIN_SPLIT_LEN) return false;

        List<String> pieces = split(trimmed);
        if (pieces.size() <= 1) return false;

        QueueState st = QUEUES.computeIfAbsent(entityUuid, k -> new QueueState());
        synchronized (st) {
            // If previous turn still had pieces queued, append gracefully without losing anything
            boolean wasEmpty = st.pending.isEmpty();
            if (wasEmpty) {
                String first = pieces.get(0);
                for (int i = 1; i < pieces.size(); i++) {
                    st.pending.addLast(pieces.get(i));
                }
                st.nextDueMs = System.currentTimeMillis() + delayFor(first);
                emitGuarded(first, sink);
            } else {
                for (String p : pieces) {
                    st.pending.addLast(p);
                }
            }
        }
        return true;
    }

    public static void tick(UUID entityUuid, Consumer<String> sink) {
        if (entityUuid == null || sink == null) return;
        QueueState st = QUEUES.get(entityUuid);
        if (st == null) return;
        String next = null;
        long now = System.currentTimeMillis();
        synchronized (st) {
            if (st.pending.isEmpty() || now < st.nextDueMs) return;
            next = st.pending.pollFirst();
            if (next != null) {
                st.nextDueMs = now + delayFor(next);
            }
        }
        if (next != null) {
            emitGuarded(next, sink);
        }
    }

    /** Flushes any remaining queued sentences immediately when a brand-new turn begins. */
    public static void flush(UUID entityUuid, Consumer<String> sink) {
        if (entityUuid == null || sink == null) return;
        QueueState st = QUEUES.get(entityUuid);
        if (st == null) return;
        List<String> rest = new ArrayList<>();
        synchronized (st) {
            while (!st.pending.isEmpty()) {
                rest.add(st.pending.pollFirst());
            }
        }
        for (String p : rest) {
            emitGuarded(p, sink);
        }
    }

    /** Clears pending bubbles if the companion is explicitly halted/interrupted. */
    public static void clear(UUID entityUuid) {
        if (entityUuid == null) return;
        QueueState st = QUEUES.get(entityUuid);
        if (st != null) {
            synchronized (st) {
                st.pending.clear();
            }
        }
    }

    /** Pure sentence splitter (tested standalone too). Preserves 100% of original text. */
    public static List<String> split(String text) {
        if (text == null) return List.of();
        String norm = text.replace("\r\n", "\n").replace('\r', '\n').trim();
        if (norm.isEmpty()) return List.of();

        // Step 1: Hard split on newlines and strong sentence enders (。！？!?)
        List<String> raw = new ArrayList<>();
        StringBuilder cur = new StringBuilder();
        int n = norm.length();
        for (int i = 0; i < n; i++) {
            char c = norm.charAt(i);
            if (c == '\n') {
                String seg = cur.toString().trim();
                if (!seg.isEmpty()) raw.add(seg);
                cur.setLength(0);
                continue;
            }
            cur.append(c);
            if (isHardEnd(norm, i)) {
                // Consume trailing repeated punctuation / closing quotes / ellipsis
                while (i + 1 < n && isTrailingCluster(norm.charAt(i + 1))) {
                    cur.append(norm.charAt(++i));
                }
                String seg = cur.toString().trim();
                if (!seg.isEmpty()) raw.add(seg);
                cur.setLength(0);
            }
        }
        String tail = cur.toString().trim();
        if (!tail.isEmpty()) raw.add(tail);

        // Step 2: Soft-split overly long single segments (> 40 chars) at comma/semicolon near middle
        List<String> refined = new ArrayList<>();
        for (String seg : raw) {
            if (seg.length() <= SOFT_TARGET_LEN + 6) {
                refined.add(seg);
            } else {
                softSplitInto(seg, refined);
            }
        }

        // Step 3: Merge tiny fragments (<= 5 chars) into neighbor so bubbles feel natural
        List<String> merged = new ArrayList<>();
        for (String seg : refined) {
            if (seg.isEmpty()) continue;
            if (!merged.isEmpty() && seg.length() <= 5) {
                int lastIdx = merged.size() - 1;
                merged.set(lastIdx, merged.get(lastIdx) + seg);
            } else if (!merged.isEmpty() && merged.get(merged.size() - 1).length() <= 5 && merged.get(merged.size() - 1).length() + seg.length() <= 38) {
                int lastIdx = merged.size() - 1;
                merged.set(lastIdx, merged.get(lastIdx) + seg);
            } else {
                merged.add(seg);
            }
        }

        // Step 4: Cap at MAX_PIECES by merging tail into last bubble (never drop any text!)
        if (merged.size() > MAX_PIECES) {
            StringBuilder last = new StringBuilder(merged.get(MAX_PIECES - 1));
            for (int i = MAX_PIECES; i < merged.size(); i++) {
                last.append(" ").append(merged.get(i));
            }
            List<String> capped = new ArrayList<>(merged.subList(0, MAX_PIECES - 1));
            capped.add(last.toString());
            return capped;
        }
        return merged;
    }

    private static boolean isHardEnd(String s, int i) {
        char c = s.charAt(i);
        if (c == '。' || c == '！' || c == '？' || c == '!' || c == '?') {
            return true;
        }
        if (c == '…') {
            // Only split at end of ellipsis run if preceded by >= 6 chars
            boolean nextEllipsis = (i + 1 < s.length() && s.charAt(i + 1) == '…');
            return !nextEllipsis && i >= 6;
        }
        if (c == '.') {
            // Avoid splitting decimals (3.14) or file extensions (.ysm) or single dots in English abbreviations
            boolean prevDigit = (i > 0 && Character.isDigit(s.charAt(i - 1)));
            boolean nextDigit = (i + 1 < s.length() && Character.isDigit(s.charAt(i + 1)));
            if (prevDigit && nextDigit) return false;
            boolean nextSpaceOrEnd = (i + 1 >= s.length() || Character.isWhitespace(s.charAt(i + 1)));
            return nextSpaceOrEnd && i >= 6;
        }
        return false;
    }

    private static boolean isTrailingCluster(char c) {
        return c == '！' || c == '？' || c == '!' || c == '?' || c == '。' || c == '…'
            || c == '”' || c == '’' || c == '」' || c == '』' || c == ')' || c == '）' || c == '~' || c == '～';
    }

    private static void softSplitInto(String seg, List<String> out) {
        String rem = seg.trim();
        int safety = 0;
        while (rem.length() > SOFT_TARGET_LEN + 6 && safety++ < 6) {
            int mid = rem.length() / 2;
            int bestIdx = -1;
            int bestDist = Integer.MAX_VALUE;
            for (int i = 10; i < rem.length() - 8; i++) {
                char c = rem.charAt(i);
                if (c == '，' || c == '；' || c == ';' || (c == ',' && !(Character.isDigit(rem.charAt(i - 1)) && Character.isDigit(rem.charAt(i + 1))))) {
                    int dist = Math.abs(i - Math.min(SOFT_TARGET_LEN, mid));
                    if (dist < bestDist) {
                        bestDist = dist;
                        bestIdx = i;
                    }
                }
            }
            if (bestIdx < 0) break;
            out.add(rem.substring(0, bestIdx + 1).trim());
            rem = rem.substring(bestIdx + 1).trim();
        }
        if (!rem.isEmpty()) out.add(rem);
    }
}
