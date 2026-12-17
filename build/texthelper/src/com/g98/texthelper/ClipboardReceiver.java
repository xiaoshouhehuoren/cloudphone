package com.g98.texthelper;

import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Base64;
import java.util.Arrays;
import java.io.File;
import java.io.IOException;
import java.nio.file.Files;

/**
 * Narrow helper adapter: set the primary clipboard using only public SDK APIs.
 *
 * This is deliberately not an input method. The receiver is guarded by a
 * signature-level permission and by a per-install token provisioned by the
 * host in this app's private files directory. It never logs or returns the
 * text. The broadcast result is a numeric byte count or a short error class.
 */
public final class ClipboardReceiver extends BroadcastReceiver {
    public static final String ACTION_SET_CLIPBOARD =
            "com.g98.texthelper.action.SET_CLIPBOARD";
    public static final String EXTRA_TEXT_B64 = "text_b64";
    public static final String EXTRA_AUTH_TOKEN = "auth_token";
    private static final String TOKEN_FILE_NAME = "uinput_auth.token";
    private static final int MAX_TOKEN_BYTES = 128;
    /**
     * At most 32 KiB of UTF-8 text. The host bridge's 64 KiB line budget also
     * includes the raw-command prefix and Base64 expansion.
     */
    public static final int MAX_TEXT_BYTES = 32 * 1024;

    private static final String TAG = "G98TextHelper";
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || !ACTION_SET_CLIPBOARD.equals(intent.getAction())) {
            return; // not ours; do not consume/touch the clipboard
        }
        if (!isAuthorized(context, intent)) {
            deliverResult(Activity.RESULT_CANCELED, "ERR:Unauthorized");
            return;
        }
        try {
            String encoded = intent.getStringExtra(EXTRA_TEXT_B64);
            if (encoded == null) {
                throw new IllegalArgumentException("missing extra");
            }
            // java.util.Base64 rejects whitespace and malformed padding,
            // matching the host-side strict Base64 contract.
            byte[] raw = Base64.getDecoder().decode(encoded);
            if (raw.length > MAX_TEXT_BYTES) {
                throw new IllegalArgumentException("payload over " + MAX_TEXT_BYTES + " bytes");
            }
            String text = StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(ByteBuffer.wrap(raw))
                    .toString();
            ClipboardManager clipboard = (ClipboardManager)
                    context.getSystemService(Context.CLIPBOARD_SERVICE);
            if (clipboard == null) {
                throw new IllegalStateException("clipboard service unavailable");
            }
            clipboard.setPrimaryClip(ClipData.newPlainText("G98 PoC input", text));
            // Evidence for the host comes from a real paste/readback, not this ack.
            deliverResult(Activity.RESULT_OK, "OK:" + raw.length);
        } catch (CharacterCodingException exc) {
            deliverResult(Activity.RESULT_CANCELED, "ERR:InvalidUtf8");
        } catch (IllegalArgumentException exc) {
            deliverResult(Activity.RESULT_CANCELED, "ERR:InvalidPayload");
        } catch (SecurityException exc) {
            deliverResult(Activity.RESULT_CANCELED, "ERR:PermissionDenied");
        } catch (RuntimeException exc) {
            deliverResult(Activity.RESULT_CANCELED, "ERR:" + exc.getClass().getSimpleName());
            Log.w(TAG, "clipboard write failed: " + exc.getClass().getSimpleName());
        }
    }

    private static boolean isAuthorized(Context context, Intent intent) {
        String provided = intent.getStringExtra(EXTRA_AUTH_TOKEN);
        if (provided == null) {
            return false;
        }
        try {
            File tokenFile = new File(context.getFilesDir(), TOKEN_FILE_NAME);
            if (!tokenFile.isFile() || tokenFile.length() > MAX_TOKEN_BYTES) {
                return false;
            }
            byte[] stored = Files.readAllBytes(tokenFile.toPath());
            int end = stored.length;
            while (end > 0 && (stored[end - 1] == '\n' || stored[end - 1] == '\r')) {
                end--;
            }
            stored = Arrays.copyOf(stored, end);
            if (stored.length == 0) {
                return false;
            }
            byte[] supplied = provided.getBytes(StandardCharsets.UTF_8);
            return MessageDigest.isEqual(stored, supplied);
        } catch (IOException | RuntimeException exc) {
            return false;
        }
    }

    private void deliverResult(int code, String data) {
        if (isOrderedBroadcast()) {
            setResultCode(code);
            setResultData(data);
        }
    }
}
