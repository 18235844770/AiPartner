package com.ailove.companion;

import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.util.Base64;
import androidx.core.content.FileProvider;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileOutputStream;
import java.security.MessageDigest;
import java.util.Arrays;

@CapacitorPlugin(name = "AppUpdate")
public class AppUpdatePlugin extends Plugin {
    private File apk;
    private FileOutputStream stream;
    private MessageDigest digest;
    private long expectedSize, received;
    private int expectedVersion;
    private String expectedHash;
    private boolean verified;

    private long version(PackageInfo info) {
        return Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
    }

    @PluginMethod
    public void getVersion(PluginCall call) {
        try {
            PackageInfo info = getContext().getPackageManager().getPackageInfo(getContext().getPackageName(), 0);
            JSObject result = new JSObject();
            result.put("versionCode", version(info));
            result.put("versionName", info.versionName);
            call.resolve(result);
        } catch (Exception e) { call.reject("无法读取版本", e); }
    }

    private void discard() {
        verified = false;
        try { if (stream != null) stream.close(); } catch (Exception ignored) { }
        stream = null;
        if (apk != null) apk.delete();
    }

    @PluginMethod
    public synchronized void begin(PluginCall call) {
        discard();
        try {
            Integer size = call.getInt("size");
            Integer code = call.getInt("versionCode");
            String hash = call.getString("sha256");
            if (size == null || size <= 0 || size > 1073741824L || code == null || hash == null || !hash.matches("[a-f0-9]{64}")) throw new IllegalArgumentException();
            if (code <= version(getContext().getPackageManager().getPackageInfo(getContext().getPackageName(), 0))) throw new IllegalArgumentException();
            File dir = new File(getContext().getCacheDir(), "updates");
            if (!dir.isDirectory() && !dir.mkdirs()) throw new IllegalStateException();
            apk = new File(dir, "pending.apk");
            stream = new FileOutputStream(apk);
            digest = MessageDigest.getInstance("SHA-256");
            expectedSize = size; expectedVersion = code; expectedHash = hash; received = 0;
            call.resolve();
        } catch (Exception e) { discard(); call.reject("无法创建更新文件", e); }
    }

    @PluginMethod
    public synchronized void append(PluginCall call) {
        try {
            byte[] data = Base64.decode(call.getString("data", ""), Base64.NO_WRAP);
            if (stream == null || data.length == 0 || received + data.length > expectedSize) throw new IllegalStateException();
            stream.write(data); digest.update(data); received += data.length;
            call.resolve();
        } catch (Exception e) { discard(); call.reject("下载写入失败", e); }
    }

    @PluginMethod
    public synchronized void finish(PluginCall call) {
        try {
            if (stream == null || received != expectedSize) throw new IllegalStateException();
            stream.close(); stream = null;
            StringBuilder hash = new StringBuilder();
            for (byte b : digest.digest()) hash.append(String.format("%02x", b & 255));
            if (!expectedHash.equals(hash.toString())) throw new SecurityException("SHA-256 mismatch");
            PackageManager pm = getContext().getPackageManager();
            PackageInfo candidate = pm.getPackageArchiveInfo(apk.getAbsolutePath(), PackageManager.GET_SIGNATURES);
            PackageInfo installed = pm.getPackageInfo(getContext().getPackageName(), PackageManager.GET_SIGNATURES);
            if (candidate == null || !installed.packageName.equals(candidate.packageName) || version(candidate) != expectedVersion || version(candidate) <= version(installed)
                    || candidate.signatures == null || installed.signatures == null || installed.signatures.length == 0
                    || !Arrays.equals(candidate.signatures, installed.signatures)) throw new SecurityException("APK identity mismatch");
            verified = true;
            call.resolve();
        } catch (Exception e) { discard(); call.reject("安装包校验失败", e); }
    }

    @PluginMethod
    public synchronized void cancel(PluginCall call) { discard(); call.resolve(); }

    @PluginMethod
    public synchronized void install(PluginCall call) {
        try {
            if (!verified || apk == null || !apk.isFile()) throw new SecurityException();
            if (Build.VERSION.SDK_INT >= 26 && !getContext().getPackageManager().canRequestPackageInstalls()) {
                getActivity().startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + getContext().getPackageName())));
                JSObject result = new JSObject(); result.put("permissionRequired", true); call.resolve(result); return;
            }
            Uri uri = FileProvider.getUriForFile(getContext(), getContext().getPackageName() + ".fileprovider", apk);
            Intent intent = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            getActivity().startActivity(intent);
            JSObject result = new JSObject(); result.put("permissionRequired", false); call.resolve(result);
        } catch (Exception e) { call.reject("无法打开系统安装器", e); }
    }
}
