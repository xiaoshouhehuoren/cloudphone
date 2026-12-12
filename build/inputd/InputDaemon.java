package inputd;

import android.content.ClipData;
import android.hardware.input.InputManager;
import android.os.IBinder;
import android.os.SystemClock;
import android.util.Base64;
import android.view.InputDevice;
import android.view.InputEvent;
import android.view.KeyEvent;
import android.view.MotionEvent;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;

public class InputDaemon {
    private static Object im;
    private static Method inject;
    private static long downTime = 0L;

    private static Object clipboard;
    private static Method setClipMethod;
    private static int setClipArity = 0;
    private static String clipPkg = null;

    public static void main(String[] args) throws Exception {
        Class<?> imCls = Class.forName("android.hardware.input.InputManager");
        im = imCls.getMethod("getInstance").invoke(null);
        inject = imCls.getMethod("injectInputEvent", InputEvent.class, int.class);
        initClipboard();
        System.out.println("READY");
        System.out.flush();

        BufferedReader br = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String line;
        while ((line = br.readLine()) != null) {
            line = line.trim();
            if (line.isEmpty()) continue;
            try {
                handle(line);
            } catch (Exception e) {
                System.out.println("ERR " + e);
                System.out.flush();
            }
        }
    }

    private static void initClipboard() {
        try {
            Class<?> sm = Class.forName("android.os.ServiceManager");
            IBinder binder = (IBinder) sm.getMethod("getService", String.class).invoke(null, "clipboard");
            if (binder == null) return;
            Class<?> stub = Class.forName("android.content.IClipboard$Stub");
            clipboard = stub.getMethod("asInterface", IBinder.class).invoke(null, binder);
            if (clipboard == null) return;
            for (Method m : clipboard.getClass().getMethods()) {
                if (!"setPrimaryClip".equals(m.getName())) continue;
                Class<?>[] p = m.getParameterTypes();
                if (p.length >= 2 && p[0] == ClipData.class && p[1] == String.class) {
                    setClipMethod = m;
                    setClipArity = p.length;
                    break;
                }
            }
        } catch (Exception e) {
            System.out.println("CLIP_INIT_ERR " + e);
            System.out.flush();
        }
    }

    private static void invokeSetClip(ClipData clip, String pkg) throws Exception {
        switch (setClipArity) {
            case 2:
                setClipMethod.invoke(clipboard, clip, pkg);
                break;
            case 3:
                setClipMethod.invoke(clipboard, clip, pkg, 0);
                break;
            case 4:
                setClipMethod.invoke(clipboard, clip, pkg, null, 0);
                break;
            case 5:
                setClipMethod.invoke(clipboard, clip, pkg, null, 0, 0);
                break;
            default:
                throw new IllegalStateException("unsupported setPrimaryClip arity=" + setClipArity);
        }
    }

    private static boolean setClipboardText(String text) throws Exception {
        if (clipboard == null || setClipMethod == null) {
            initClipboard();
        }
        if (clipboard == null || setClipMethod == null) {
            return false;
        }
        ClipData clip = ClipData.newPlainText(null, text);
        if (clipPkg != null) {
            try {
                invokeSetClip(clip, clipPkg);
                return true;
            } catch (Exception ignored) {
                clipPkg = null;
            }
        }
        String[] candidates = new String[] { "root", "com.android.shell", "android" };
        Exception last = null;
        for (String pkg : candidates) {
            try {
                invokeSetClip(clip, pkg);
                clipPkg = pkg;
                return true;
            } catch (Exception e) {
                last = e;
            }
        }
        if (last != null) throw last;
        return false;
    }

    private static void handle(String line) throws Exception {
        char cmd = line.charAt(0);
        if (cmd == 'P' && line.length() > 2 && line.charAt(1) == ' ') {
            String b64 = line.substring(2).trim();
            byte[] raw = Base64.decode(b64, Base64.DEFAULT);
            String text = new String(raw, StandardCharsets.UTF_8);
            boolean ok = setClipboardText(text);
            if (!ok) {
                System.out.println("PASTE ok=false");
                System.out.flush();
                return;
            }
            Thread.sleep(20);
            sendKey(KeyEvent.KEYCODE_PASTE);
            System.out.println("PASTE ok=true pkg=" + clipPkg + " len=" + text.length());
            System.out.flush();
            return;
        }
        if (cmd == 'C' && line.length() > 2 && line.charAt(1) == ' ') {
            String b64 = line.substring(2).trim();
            byte[] raw = Base64.decode(b64, Base64.DEFAULT);
            String text = new String(raw, StandardCharsets.UTF_8);
            boolean ok = setClipboardText(text);
            System.out.println("CLIP ok=" + ok + " pkg=" + clipPkg + " len=" + text.length());
            System.out.flush();
            return;
        }

        String[] parts = line.split("\\s+");
        if (cmd == 'K' && parts.length >= 2) {
            int code = Integer.parseInt(parts[1]);
            sendKey(code);
            return;
        }
        if (parts.length < 3) return;
        float x = Float.parseFloat(parts[1]);
        float y = Float.parseFloat(parts[2]);
        if (cmd == 'D') {
            downTime = SystemClock.uptimeMillis();
            sendMotion(MotionEvent.ACTION_DOWN, x, y);
        } else if (cmd == 'M') {
            sendMotion(MotionEvent.ACTION_MOVE, x, y);
        } else if (cmd == 'U') {
            sendMotion(MotionEvent.ACTION_UP, x, y);
        } else if (cmd == 'T') {
            downTime = SystemClock.uptimeMillis();
            sendMotion(MotionEvent.ACTION_DOWN, x, y);
            Thread.sleep(35);
            sendMotion(MotionEvent.ACTION_UP, x, y);
        }
    }

    private static void sendMotion(int action, float x, float y) throws Exception {
        long now = SystemClock.uptimeMillis();
        if (downTime == 0L) downTime = now;
        MotionEvent ev = MotionEvent.obtain(downTime, now, action, x, y, 0);
        ev.setSource(InputDevice.SOURCE_TOUCHSCREEN);
        try {
            Object res = inject.invoke(im, ev, 0);
            if (!Boolean.TRUE.equals(res)) {
                System.out.println("EV " + action + " ok=" + res);
                System.out.flush();
            }
        } finally {
            ev.recycle();
        }
    }

    private static void sendKey(int code) throws Exception {
        long now = SystemClock.uptimeMillis();
        KeyEvent down = new KeyEvent(now, now, KeyEvent.ACTION_DOWN, code, 0, 0, -1, 0, 0, InputDevice.SOURCE_KEYBOARD);
        KeyEvent up = new KeyEvent(now, now, KeyEvent.ACTION_UP, code, 0, 0, -1, 0, 0, InputDevice.SOURCE_KEYBOARD);
        Object r1 = inject.invoke(im, down, 0);
        Object r2 = inject.invoke(im, up, 0);
        if (!Boolean.TRUE.equals(r1) || !Boolean.TRUE.equals(r2)) {
            System.out.println("EV K" + code + " ok=" + r1 + "/" + r2);
            System.out.flush();
        }
    }
}
