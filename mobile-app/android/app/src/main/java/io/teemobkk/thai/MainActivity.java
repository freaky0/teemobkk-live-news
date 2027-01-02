package io.teemobkk.thai;

import android.os.Bundle;
import android.webkit.WebView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    private long lastBackPressedAt = 0L;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (getWindow() != null) {
            getWindow().setStatusBarColor(0xFF0F172A);
            getWindow().setNavigationBarColor(0xFF0F172A);
        }

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView webView = getBridge() != null ? getBridge().getWebView() : null;
                String currentUrl = webView != null ? webView.getUrl() : null;

                // When already on the /thai/ home screen, do NOT loop back through tab history.
                if (webView != null && !isHomeUrl(currentUrl) && webView.canGoBack()) {
                    webView.goBack();
                    return;
                }

                long now = System.currentTimeMillis();
                if (now - lastBackPressedAt < 2000L) {
                    finish();
                    return;
                }
                lastBackPressedAt = now;
                Toast.makeText(MainActivity.this, "한 번 더 누르면 앱이 종료됩니다.", Toast.LENGTH_SHORT).show();
            }
        });
    }

    private boolean isHomeUrl(String url) {
        if (url == null || url.isEmpty()) {
            return true;
        }
        String clean = url.split("[?#]")[0];
        return clean.equals("https://teemobkk.io/thai")
            || clean.equals("https://teemobkk.io/thai/")
            || clean.equals("https://teemobkk.io")
            || clean.equals("https://teemobkk.io/");
    }
}
