package cn.zhianxingluo.zhinan.echo;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.util.Base64;
import android.view.View;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebMessage;
import android.webkit.WebMessagePort;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Collections;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

public final class MainActivity extends Activity {
    private static final int PICK_FILES = 101;
    private static final int SAVE_FILE = 102;
    private static final long MAX_DOWNLOAD = 512L * 1024 * 1024;
    private static final String CSP = "default-src 'self'; img-src 'self' data: blob:; "
        + "style-src 'self' 'unsafe-inline'; script-src 'self'; font-src 'self' data:; "
        + "connect-src 'self'; frame-src 'self' blob:; worker-src 'self' blob:; object-src 'none'; base-uri 'self'";

    private final Uri origin = Uri.parse(BuildConfig.SERVER_ORIGIN);
    private WebView webView;
    private Button connectionBanner;
    private ValueCallback<Uri[]> pickerResult;
    private WebMessagePort filePort;
    private File pendingFile;
    private OutputStream pendingStream;
    private long bytesReceived;
    private long expectedSize;
    private String fileName;
    private String mimeType;
    private boolean choosingDestination;
    private boolean probing;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        setVolumeControlStream(android.media.AudioManager.STREAM_MUSIC);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        connectionBanner = new Button(this);
        connectionBanner.setText("连接服务器失败 · 点此重试");
        connectionBanner.setTextColor(0xff6b469b);
        connectionBanner.setVisibility(View.GONE);
        connectionBanner.setOnClickListener(v -> {
            probeConnection();
            webView.reload();
        });
        root.addView(connectionBanner, new LinearLayout.LayoutParams(-1, -2));
        webView = new WebView(this);
        root.addView(webView, new LinearLayout.LayoutParams(-1, 0, 1f));
        setContentView(root);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setUserAgentString(settings.getUserAgentString() + " ZhinanEchoAndroid/1.0.0");
        webView.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                if (sameOrigin(url)) return false;
                if (request.isForMainFrame() && request.hasGesture()) openExternal(url);
                return true;
            }

            @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                if (!sameOrigin(request.getUrl()) || !"GET".equals(request.getMethod())) return null;
                return localAsset(request.getUrl());
            }

            @Override public void onPageFinished(WebView view, String url) {
                Uri page = Uri.parse(url);
                if (sameOrigin(page) && "/".equals(page.getPath())) attachFilePort();
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (pickerResult != null) pickerResult.onReceiveValue(null);
                pickerResult = callback;
                try {
                    startActivityForResult(params.createIntent(), PICK_FILES);
                } catch (RuntimeException error) {
                    pickerResult = null;
                    callback.onReceiveValue(null);
                    toast("系统文件选择器不可用");
                }
                return true;
            }
        });
        webView.setDownloadListener((url, agent, disposition, mime, length) -> downloadBundledResource(Uri.parse(url), mime));
        webView.loadUrl(BuildConfig.SERVER_ORIGIN + "/");
        probeConnection();
    }

    private boolean sameOrigin(Uri uri) {
        return origin.getScheme().equals(uri.getScheme()) && origin.getHost().equals(uri.getHost())
            && effectivePort(origin) == effectivePort(uri) && uri.getUserInfo() == null;
    }

    private int effectivePort(Uri uri) {
        if (uri.getPort() >= 0) return uri.getPort();
        return "https".equals(uri.getScheme()) ? 443 : 80;
    }

    private boolean matchesAsset(String path) {
        return path != null && (path.equals("/") || path.equals("/index.html") || path.equals("/favicon.svg")
            || path.startsWith("/assets/") || path.startsWith("/pdfjs/") || path.startsWith("/downloads/"));
    }

    private WebResourceResponse localAsset(Uri url) {
        String path = url.getPath();
        if (!matchesAsset(path)) return null;
        if (path.contains("..") || path.contains("\\") || path.indexOf(0) >= 0) return missingAsset();
        String name = path.equals("/") ? "index.html" : path.substring(1);
        try {
            InputStream content = getAssets().open("web/" + name);
            String mime = assetMime(name);
            Map<String, String> headers = new HashMap<>();
            headers.put("X-Content-Type-Options", "nosniff");
            headers.put("Cache-Control", "no-store");
            if (name.equals("index.html")) headers.put("Content-Security-Policy", CSP);
            String encoding = mime.startsWith("text/") || mime.equals("application/javascript") ? "UTF-8" : null;
            return new WebResourceResponse(mime, encoding, 200, "OK", headers, content);
        } catch (java.io.IOException absent) {
            return missingAsset();
        }
    }

    private WebResourceResponse missingAsset() {
        return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", Collections.emptyMap(),
            new java.io.ByteArrayInputStream(new byte[0]));
    }

    private String assetMime(String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        if (lower.endsWith(".js") || lower.endsWith(".mjs")) return "application/javascript";
        if (lower.endsWith(".css")) return "text/css";
        if (lower.endsWith(".html")) return "text/html";
        if (lower.endsWith(".svg")) return "image/svg+xml";
        if (lower.endsWith(".wasm")) return "application/wasm";
        if (lower.endsWith(".zip")) return "application/zip";
        String ext = android.webkit.MimeTypeMap.getFileExtensionFromUrl(name);
        String mime = android.webkit.MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        return mime != null ? mime : "application/octet-stream";
    }

    private void probeConnection() {
        if (probing) return;
        probing = true;
        new Thread(() -> {
            boolean ok = false;
            HttpURLConnection connection = null;
            try {
                connection = (HttpURLConnection) new URL(BuildConfig.SERVER_ORIGIN + "/api/health").openConnection();
                connection.setInstanceFollowRedirects(false);
                connection.setConnectTimeout(6500);
                connection.setReadTimeout(6500);
                ok = connection.getResponseCode() == 200;
            } catch (java.io.IOException ignored) {
                // Leave the bundled page available when the service cannot be reached.
            } finally {
                if (connection != null) connection.disconnect();
            }
            final boolean online = ok;
            runOnUiThread(() -> {
                probing = false;
                if (!isFinishing() && !isDestroyed()) connectionBanner.setVisibility(online ? View.GONE : View.VISIBLE);
            });
        }, "echo-health").start();
    }

    private void attachFilePort() {
        if (choosingDestination) return;
        clearDownload();
        if (filePort != null) filePort.close();
        WebMessagePort[] channel = webView.createWebMessageChannel();
        filePort = channel[0];
        filePort.setWebMessageCallback(new WebMessagePort.WebMessageCallback() {
            @Override public void onMessage(WebMessagePort port, WebMessage message) {
                receiveFileMessage(port, message.getData());
            }
        });
        webView.postWebMessage(new WebMessage("zhinan-echo-files-v1", new WebMessagePort[] {channel[1]}), origin);
    }

    private void receiveFileMessage(WebMessagePort port, String message) {
        try {
            JSONObject payload = new JSONObject(message);
            switch (payload.getString("type")) {
                case "begin":
                    if (choosingDestination) throw new IllegalStateException();
                    clearDownload();
                    expectedSize = payload.getLong("size");
                    if (expectedSize < 0 || expectedSize > MAX_DOWNLOAD || expectedSize > getCacheDir().getUsableSpace()) {
                        respond(port, "文件超出保存上限或手机存储空间不足");
                        return;
                    }
                    fileName = safeName(payload.getString("name"));
                    String mime = payload.optString("mime").split(";", 2)[0];
                    mimeType = mime.matches("[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+") ? mime : "application/octet-stream";
                    pendingFile = File.createTempFile("echo-export-", ".tmp", getCacheDir());
                    pendingStream = new FileOutputStream(pendingFile);
                    respond(port, "ok");
                    break;
                case "chunk":
                    String chunk = payload.getString("data");
                    if (pendingStream == null || chunk.length() > 65536) throw new IllegalStateException();
                    byte[] data = Base64.decode(chunk, Base64.NO_WRAP);
                    if (bytesReceived + data.length > expectedSize) throw new IllegalStateException();
                    pendingStream.write(data);
                    bytesReceived += data.length;
                    respond(port, "ok");
                    break;
                case "commit":
                    if (pendingStream == null || bytesReceived != expectedSize) throw new IllegalStateException();
                    pendingStream.close();
                    pendingStream = null;
                    chooseDestination();
                    break;
                case "abort":
                    if (!choosingDestination) clearDownload();
                    break;
                default:
                    respond(port, "不支持该文件操作");
            }
        } catch (Exception error) {
            if (!choosingDestination) clearDownload();
            respond(port, "手机保存文件失败，请重试");
        }
    }

    private String safeName(String value) {
        String clean = value.replaceAll("[\\x00-\\x1f\\\\/:*?\"<>|]", "_").trim();
        return clean.isEmpty() ? "Echo-文件" : clean.substring(0, Math.min(clean.length(), 180));
    }

    private void chooseDestination() {
        Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
            .setType(mimeType).putExtra(Intent.EXTRA_TITLE, fileName);
        startActivityForResult(save, SAVE_FILE);
        choosingDestination = true;
    }

    private void downloadBundledResource(Uri uri, String mime) {
        if (!sameOrigin(uri) || uri.getPath() == null || !uri.getPath().startsWith("/downloads/") || uri.getPath().contains("..")) {
            toast("请从应用内的下载按钮保存文件");
            return;
        }
        if (choosingDestination || pendingFile != null) return;
        try (InputStream input = getAssets().open("web" + uri.getPath())) {
            pendingFile = File.createTempFile("echo-export-", ".tmp", getCacheDir());
            try (OutputStream output = new FileOutputStream(pendingFile)) { copy(input, output); }
            fileName = safeName(uri.getLastPathSegment());
            mimeType = mime == null ? "application/octet-stream" : mime;
            chooseDestination();
        } catch (Exception error) {
            clearDownload();
            toast("下载失败，请重试");
        }
    }

    private void copy(InputStream source, OutputStream destination) throws java.io.IOException {
        byte[] buffer = new byte[64 * 1024];
        int count;
        while ((count = source.read(buffer)) != -1) destination.write(buffer, 0, count);
    }

    private void respond(WebMessagePort port, String text) {
        if (port == null) return;
        try { port.postMessage(new WebMessage(text)); }
        catch (IllegalStateException closed) { /* The page may have been replaced. */ }
    }

    private void clearDownload() {
        if (pendingStream != null) {
            try { pendingStream.close(); } catch (java.io.IOException ignored) { }
        }
        if (pendingFile != null) pendingFile.delete();
        pendingStream = null;
        pendingFile = null;
        bytesReceived = 0;
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == PICK_FILES && pickerResult != null) {
            pickerResult.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
            pickerResult = null;
            return;
        }
        if (request != SAVE_FILE) return;
        WebMessagePort port = filePort;
        if (result != RESULT_OK || data == null || data.getData() == null || pendingFile == null) {
            choosingDestination = false;
            clearDownload();
            respond(port, "cancelled");
            return;
        }
        Uri uri = data.getData();
        File file = pendingFile;
        pendingFile = null;
        new Thread(() -> {
            boolean saved = false;
            try (InputStream input = new FileInputStream(file);
                 OutputStream output = getContentResolver().openOutputStream(uri, "w")) {
                if (output != null) { copy(input, output); saved = true; }
            } catch (java.io.IOException | SecurityException ignored) {
                // Picker permissions and storage can change while the app is in the background.
            } finally { file.delete(); }
            final boolean success = saved;
            runOnUiThread(() -> {
                choosingDestination = false;
                respond(port, success ? "ok" : "保存失败，请检查可用空间");
                toast(success ? "文件已保存" : "文件未保存");
            });
        }, "echo-save").start();
    }

    private void openExternal(Uri uri) {
        String scheme = uri.getScheme();
        if (!"https".equals(scheme) && !"http".equals(scheme) && !"webcal".equals(scheme)) return;
        try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); }
        catch (RuntimeException error) { toast("手机上没有可打开此链接的应用"); }
    }

    private void toast(String text) { Toast.makeText(this, text, Toast.LENGTH_SHORT).show(); }

    @Override public void onBackPressed() {
        webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('echo:android-back', {cancelable:true}));", consumed -> {
            if ("false".equals(consumed)) return;
            if (webView.canGoBack()) webView.goBack();
            else moveTaskToBack(true);
        });
    }

    @Override protected void onDestroy() {
        clearDownload();
        if (filePort != null) filePort.close();
        if (webView != null) webView.destroy();
        super.onDestroy();
    }
}
