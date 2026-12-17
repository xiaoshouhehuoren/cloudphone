package com.g98.texthelper;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.Binder;
import android.os.Bundle;
import android.os.Process;
import android.util.Base64;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.regex.Pattern;

/**
 * Narrow Binder entry point for the controlled IME.
 *
 * The exported ContentProvider only accepts the two call() methods below. It
 * is protected by the signature-level BIND_TEXT_GATEWAY permission, a root or
 * same-app caller UID check, and the per-instance random token stored privately
 * in files/uinput_auth.token. No token or text is logged or put in argv/env.
 * The actual text insertion is performed by the controlled InputMethodService.
 */
public final class G98TextGatewayProvider extends ContentProvider {
    public static final String AUTHORITY = "com.g98.texthelper.textgateway";
    public static final String METHOD_STATUS = "status";
    public static final String METHOD_COMMIT_TEXT = "commitText";
    public static final String KEY_RESULT = "result";
    public static final String KEY_TEXT = "text";

    private static final String TOKEN_FILE_NAME = "uinput_auth.token";
    private static final int MAX_TOKEN_BYTES = 128;
    private static final int MAX_TEXT_BYTES = 32 * 1024;
    private static final Pattern BASE64_RE =
            Pattern.compile("^[A-Za-z0-9+/]+={0,2}$");
    private static final Pattern TOKEN_RE =
            Pattern.compile("^[0-9a-f]{64}$");

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public Bundle call(String method, String arg, Bundle extras) {
        final Bundle reply = new Bundle();
        reply.putString(KEY_RESULT, dispatch(method, arg, extras));
        return reply;
    }

    private String dispatch(String method, String authToken, Bundle extras) {
        if (!METHOD_STATUS.equals(method) && !METHOD_COMMIT_TEXT.equals(method)) {
            return "ERR:UnknownMethod";
        }
        if (!authorized(authToken)) {
            return "ERR:Unauthorized";
        }
        if (METHOD_STATUS.equals(method)) {
            return G98InputMethodService.statusFromBinder();
        }
        final String textBase64 = extras == null ? null : extras.getString(KEY_TEXT);
        if (textBase64 == null || textBase64.length() == 0
                || textBase64.length() > MAX_TEXT_BYTES * 2
                || (textBase64.length() & 3) != 0
                || !BASE64_RE.matcher(textBase64).matches()) {
            return "ERR:InvalidPayload";
        }
        final byte[] raw;
        try {
            raw = Base64.decode(textBase64, Base64.DEFAULT);
        } catch (IllegalArgumentException exc) {
            return "ERR:InvalidPayload";
        }
        if (raw.length == 0) {
            return "ERR:EmptyText";
        }
        if (raw.length > MAX_TEXT_BYTES) {
            return "ERR:TooLarge";
        }
        final String text;
        try {
            text = StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(ByteBuffer.wrap(raw))
                    .toString();
        } catch (CharacterCodingException exc) {
            return "ERR:InvalidUtf8";
        }
        return G98InputMethodService.commitFromBinder(text, raw.length);
    }

    private boolean authorized(String authToken) {
        int uid = Binder.getCallingUid();
        if (uid != 0 && uid != Process.myUid()) {
            return false;
        }
        if (authToken == null || !TOKEN_RE.matcher(authToken).matches()) {
            return false;
        }
        final byte[] stored = readStoredToken();
        if (stored == null) {
            return false;
        }
        try {
            return MessageDigest.isEqual(stored,
                    authToken.getBytes(StandardCharsets.US_ASCII));
        } catch (RuntimeException exc) {
            return false;
        }
    }

    private byte[] readStoredToken() {
        File tokenFile = new File(getContext().getFilesDir(), TOKEN_FILE_NAME);
        if (!tokenFile.isFile() || tokenFile.length() > MAX_TOKEN_BYTES) {
            return null;
        }
        byte[] data = new byte[(int) tokenFile.length()];
        try (FileInputStream input = new FileInputStream(tokenFile)) {
            int offset = 0;
            while (offset < data.length) {
                int count = input.read(data, offset, data.length - offset);
                if (count < 0) {
                    break;
                }
                offset += count;
            }
            while (offset > 0 && (data[offset - 1] == '\n' || data[offset - 1] == '\r')) {
                offset--;
            }
            if (offset != 64) {
                return null;
            }
            byte[] token = new byte[offset];
            System.arraycopy(data, 0, token, 0, offset);
            String candidate = new String(token, StandardCharsets.US_ASCII);
            if (!TOKEN_RE.matcher(candidate).matches()) {
                return null;
            }
            return token;
        } catch (IOException | RuntimeException exc) {
            return null;
        }
    }

    @Override
    public String getType(Uri uri) {
        return null;
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection,
            String[] selectionArgs, String sortOrder) {
        return null;
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        return null;
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection,
            String[] selectionArgs) {
        return 0;
    }
}
