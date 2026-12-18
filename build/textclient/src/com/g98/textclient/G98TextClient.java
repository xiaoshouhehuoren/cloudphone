package com.g98.textclient;

import android.content.AttributionSource;
import android.os.Binder;
import android.os.Bundle;
import android.os.IBinder;
import android.os.Process;
import android.util.Log;

import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.lang.reflect.Constructor;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;

/**
 * Standalone dex launched by the host through root app_process inside wxN.
 *
 * It deliberately does not create an Application and does not call
 * Context.bindService: Android 13's ActivityManager rejects service binding
 * for an app_process that has no ApplicationThread record in AMS. Instead it
 * obtains the helper's signature-protected ContentProvider through
 * IActivityManager.getContentProviderExternal(), keeping the Binder surface
 * to the provider's two call() operations.
 *
 * Input protocol (stdin, ASCII):
 *   status:  <auth-token>\n
 *   submit:  <auth-token>\n<base64-utf8-text>\n
 *   serve:   (<auth-token>\n<base64-utf8-text>\n)* until stdin EOF
 * Each request produces exactly one gateway response line. serve reuses the
 * already-started framework process for subsequent commits so a logical text
 * operation does not pay app_process startup cost for every character. The
 * token and text never appear in argv/environ.
 */
public final class G98TextClient {
    private static final String DEBUG_TAG = "G98TextClient";
    private static final String AUTHORITY = "com.g98.texthelper.textgateway";
    private static final String KEY_RESULT = "result";
    private static final String KEY_TEXT = "text";
    private static final String CLIENT_TAG = "g98-textclient";

    /** Print exactly one protocol line; fall back to fd 1 only if stdout failed. */
    private static void emit(String line) {
        try {
            System.out.println(line);
            System.out.flush();
        } catch (Throwable ignored) {
            try (FileOutputStream out = new FileOutputStream(FileDescriptor.out)) {
                out.write((line + "\n").getBytes(StandardCharsets.US_ASCII));
                out.flush();
            } catch (Throwable ignoredAgain) {
            }
        }
    }

    private static String describe(Throwable error) {
        Throwable cause = error;
        if (cause instanceof InvocationTargetException && cause.getCause() != null) {
            cause = cause.getCause();
        }
        if (cause instanceof SecurityException) {
            return "SecurityException";
        }
        return cause.getClass().getSimpleName();
    }

    private static void logSafe(String label, Throwable error) {
        try {
            Log.w(DEBUG_TAG, label + ":" + describe(error), error);
        } catch (Throwable ignored) {
            // Binder logging is best effort only; never emit a second stdout line.
        }
    }

    /** Perform the one narrow gateway call through the framework's provider binder. */
    private static String callGateway(String mode, String authToken, String payload) {
        final int userId = Process.myUid() / 100000;
        final IBinder externalToken = new Binder();
        Object activityManager = null;
        Class<?> iActivityManager = null;
        Object provider = null;
        try {
            Class<?> activityManagerClass = Class.forName("android.app.ActivityManager");
            Method getService = activityManagerClass.getDeclaredMethod("getService");
            getService.setAccessible(true);
            activityManager = getService.invoke(null);
            if (activityManager == null) {
                return "ERR:SystemService";
            }
            iActivityManager = Class.forName("android.app.IActivityManager");
            Method getProvider = iActivityManager.getMethod("getContentProviderExternal",
                    String.class, int.class, IBinder.class, String.class);
            final Object holder;
            try {
                holder = getProvider.invoke(activityManager, AUTHORITY, userId,
                        externalToken, CLIENT_TAG);
            } catch (Throwable error) {
                logSafe("provider lookup failed", error);
                return "SecurityException".equals(describe(error))
                        ? "ERR:ProviderDenied"
                        : "ERR:ProviderLookup:" + describe(error);
            }
            if (holder == null) {
                return "ERR:ProviderUnavailable";
            }
            java.lang.reflect.Field providerField = holder.getClass().getField("provider");
            provider = providerField.get(holder);
            if (provider == null) {
                return "ERR:ProviderUnavailable";
            }

            // Android 13's public framework API has the three-argument
            // constructor (the SDK 35 stub and API 34 Builder.setPid differ).
            // Construct it reflectively so the same dex runs on this image.
            final Constructor<AttributionSource> sourceCtor =
                    AttributionSource.class.getDeclaredConstructor(
                            int.class, String.class, String.class);
            sourceCtor.setAccessible(true);
            final AttributionSource source = sourceCtor.newInstance(Process.myUid(),
                    Process.myUid() == Process.ROOT_UID ? "root" : "com.g98.texthelper",
                    CLIENT_TAG);
            final String method = "status".equals(mode) ? "status" : "commitText";
            final Bundle extras = "status".equals(mode) ? null : new Bundle();
            if (extras != null) {
                extras.putString(KEY_TEXT, payload);
            }
            final Method callMethod = provider.getClass().getMethod("call",
                    AttributionSource.class, String.class, String.class, String.class, Bundle.class);
            final Bundle result;
            try {
                result = (Bundle) callMethod.invoke(provider, source, AUTHORITY, method,
                        authToken, extras);
            } catch (Throwable error) {
                logSafe("gateway call failed", error);
                return "ERR:Call:" + describe(error);
            }
            if (result == null || result.getString(KEY_RESULT) == null) {
                return "ERR:NoResult";
            }
            return result.getString(KEY_RESULT);
        } catch (Throwable error) {
            logSafe("provider client failed", error);
            return "ERR:Client:" + describe(error);
        } finally {
            if (provider != null && activityManager != null && iActivityManager != null) {
                try {
                    Method remove = iActivityManager.getMethod(
                            "removeContentProviderExternalAsUser",
                            String.class, IBinder.class, int.class);
                    remove.invoke(activityManager, AUTHORITY, externalToken, userId);
                } catch (Throwable ignored) {
                    // Releasing the external provider reference is cleanup only.
                }
            }
        }
    }

    public static void main(String[] args) {
        final String mode = args.length == 1 ? args[0] : "";
        if ("serve".equals(mode)) {
            serve();
            // app_process keeps framework threads alive; close this reusable
            // stdin session once its host closes the pipe.
            System.exit(0);
            return;
        }
        if (!"status".equals(mode) && !"submit".equals(mode)) {
            emit("ERR:InvalidMode");
            return;
        }
        final String token;
        final String payload;
        try {
            BufferedReader reader = new BufferedReader(
                    new InputStreamReader(System.in, StandardCharsets.US_ASCII));
            token = reader.readLine();
            payload = "submit".equals(mode) ? reader.readLine() : null;
        } catch (IOException exc) {
            emit("ERR:Stdin");
            return;
        }
        if (token == null || ("submit".equals(mode) && payload == null)) {
            emit("ERR:MissingInput");
            return;
        }
        try {
            emit(callGateway(mode, token, payload));
        } catch (Throwable error) {
            logSafe("unexpected client error", error);
            emit("ERR:Client:" + describe(error));
        } finally {
            // app_process keeps framework threads alive; the host expects a
            // bounded one-shot command, so always end this disposable process.
            try {
                System.out.flush();
            } catch (RuntimeException ignored) {
            }
            System.exit(0);
        }
    }

    /** Reusable stdin request loop; one request/response per Binder commit. */
    private static void serve() {
        final BufferedReader reader = new BufferedReader(
                new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        try {
            while (true) {
                final String token = reader.readLine();
                if (token == null) {
                    return;
                }
                final String payload = reader.readLine();
                if (payload == null) {
                    emit("ERR:MissingInput");
                    return;
                }
                try {
                    emit(callGateway("submit", token, payload));
                } catch (Throwable error) {
                    logSafe("unexpected persistent client error", error);
                    emit("ERR:Client:" + describe(error));
                }
            }
        } catch (IOException exc) {
            emit("ERR:Stdin");
        }
    }
}
