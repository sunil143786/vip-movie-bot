package club.jkcinema.app;

import android.app.Activity;
import android.os.Bundle;
import android.content.Intent;
import android.content.ActivityNotFoundException;
import android.net.Uri;
import android.graphics.Color;
import android.widget.TextView;
import android.view.Gravity;
import android.view.View;

/** Minimal launcher: use the user's browser for secure login and media playback. */
public final class MainActivity extends Activity {
    private static final Uri SITE = Uri.parse("https://mere-pat-safaribot-22cf030e.koyeb.app/cinema");
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        openCinema();
    }
    private void openCinema() {
        Intent launch = new Intent(Intent.ACTION_VIEW, SITE);
        Bundle options = new Bundle();
        options.putBinder("android.support.customtabs.extra.SESSION", null);
        launch.putExtras(options);
        launch.putExtra("android.support.customtabs.extra.TOOLBAR_COLOR", Color.rgb(16,24,39));
        launch.putExtra("android.support.customtabs.extra.TITLE_VISIBILITY", 1);
        try {
            startActivity(launch);
            finish();
        } catch (ActivityNotFoundException ex) {
            TextView message = new TextView(this);
            message.setText("JK Cinema Club\n\nInstall or enable a web browser, then tap to retry.");
            message.setTextColor(Color.rgb(247,215,125));
            message.setBackgroundColor(Color.rgb(16,24,39));
            message.setTextSize(19);
            message.setGravity(Gravity.CENTER);
            message.setPadding(32,32,32,32);
            message.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { openCinema(); }
            });
            setContentView(message);
        }
    }
}
