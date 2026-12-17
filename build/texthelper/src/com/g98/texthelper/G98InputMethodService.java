package com.g98.texthelper;

import android.inputmethodservice.InputMethodService;
import android.os.Handler;
import android.os.Looper;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;

import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * Controlled, windowless IME for the G98 text path.
 *
 * The service is selected as the system default IME by the host provisioner.
 * It has no keyboard UI and only commits text received over the narrow binder
 * gateway into the currently focused editor's InputConnection. It never sets
 * the system clipboard and never injects KEYCODE_PASTE.
 */
public final class G98InputMethodService extends InputMethodService {
    private static final Object STATE_LOCK = new Object();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static G98InputMethodService sService;
    private static InputConnection sConnection;
    private static boolean sAlive;

    @Override
    public void onCreate() {
        super.onCreate();
        synchronized (STATE_LOCK) {
            sService = this;
            sAlive = true;
            sConnection = null;
        }
    }

    @Override
    public void onStartInput(EditorInfo attribute, boolean restarting) {
        super.onStartInput(attribute, restarting);
        updateConnection(getCurrentInputConnection());
    }

    @Override
    public void onStartInputView(EditorInfo info, boolean restarting) {
        super.onStartInputView(info, restarting);
        updateConnection(getCurrentInputConnection());
    }

    private static void updateConnection(InputConnection connection) {
        if (connection == null) {
            return;
        }
        synchronized (STATE_LOCK) {
            if (sAlive) {
                sConnection = connection;
            }
        }
    }

    @Override
    public void onFinishInput() {
        synchronized (STATE_LOCK) {
            sConnection = null;
        }
        super.onFinishInput();
    }

    @Override
    public void onDestroy() {
        synchronized (STATE_LOCK) {
            sConnection = null;
            sService = null;
            sAlive = false;
        }
        super.onDestroy();
    }

    static String statusFromBinder() {
        return runOnMain(new Callable<String>() {
            @Override
            public String call() {
                synchronized (STATE_LOCK) {
                    if (!sAlive || sService == null) {
                        return "ERR:IME_NOT_READY";
                    }
                    return "OK:ready=1;connection=" + (sConnection != null ? "1" : "0");
                }
            }
        });
    }

    static String commitFromBinder(final CharSequence text, final int expectedBytes) {
        return runOnMain(new Callable<String>() {
            @Override
            public String call() {
                InputConnection connection;
                synchronized (STATE_LOCK) {
                    if (!sAlive || sService == null) {
                        return "ERR:IME_NOT_READY";
                    }
                    connection = sConnection;
                }
                if (connection == null) {
                    return "ERR:NO_INPUT_CONNECTION";
                }
                try {
                    connection.beginBatchEdit();
                    boolean accepted;
                    try {
                        accepted = connection.commitText(text, 1);
                    } finally {
                        connection.endBatchEdit();
                    }
                    if (!accepted) {
                        return "ERR:COMMIT_REJECTED";
                    }
                    return "OK:bytes=" + expectedBytes;
                } catch (RuntimeException exc) {
                    return "ERR:COMMIT_FAILED:" + exc.getClass().getSimpleName();
                }
            }
        });
    }

    private static String runOnMain(final Callable<String> action) {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            try {
                return action.call();
            } catch (Exception exc) {
                return "ERR:IME_FAILED";
            }
        }
        FutureTask<String> task = new FutureTask<String>(action);
        if (!MAIN.post(task)) {
            return "ERR:IME_NOT_READY";
        }
        try {
            return task.get(8, TimeUnit.SECONDS);
        } catch (TimeoutException exc) {
            task.cancel(true);
            return "ERR:IME_TIMEOUT";
        } catch (InterruptedException exc) {
            Thread.currentThread().interrupt();
            return "ERR:IME_INTERRUPTED";
        } catch (ExecutionException exc) {
            return "ERR:IME_FAILED";
        }
    }
}
