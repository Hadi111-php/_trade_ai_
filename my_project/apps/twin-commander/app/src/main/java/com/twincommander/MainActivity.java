package com.twincommander;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.database.Cursor;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.provider.DocumentsContract;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;

/** Two-pane Android file manager built only on Android's Storage Access Framework. */
public class MainActivity extends Activity {
    private static final int PICK_LEFT = 10, PICK_RIGHT = 11;
    private final Pane[] panes = new Pane[2];
    private int activePane = 0;
    private int termuxPickerIndex = -1;
    private TextView status;
    private LinearLayout root;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        buildUi();
        for (int i = 0; i < 2; i++) {
            String saved = getPreferences(0).getString("tree" + i, null);
            if (saved != null) {
                panes[i].tree = Uri.parse(saved);
                panes[i].location = getPreferences(0).getString("location" + i, "پوشهٔ انتخاب‌شده");
                panes[i].stack.add(DocumentsContract.getTreeDocumentId(panes[i].tree));
                render(i);
            }
        }
    }

    private void buildUi() {
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(10, 8, 10, 8);
        root.setBackgroundColor(Color.rgb(18, 26, 38));
        TextView title = text("TWIN COMMANDER", 20, Color.WHITE);
        title.setGravity(Gravity.CENTER);
        root.addView(title, new LinearLayout.LayoutParams(-1, 42));
        panes[0] = makePane(0);
        panes[1] = makePane(1);
        root.addView(panes[0].view, new LinearLayout.LayoutParams(-1, 0, 1));
        View divider = new View(this);
        divider.setBackgroundColor(Color.rgb(55, 85, 115));
        root.addView(divider, new LinearLayout.LayoutParams(-1, 2));
        root.addView(panes[1].view, new LinearLayout.LayoutParams(-1, 0, 1));
        LinearLayout actions = new LinearLayout(this);
        Button copy = button("کپی ← →");
        Button move = button("انتقال ← →");
        copy.setOnClickListener(v -> transfer(false));
        move.setOnClickListener(v -> transfer(true));
        actions.addView(copy, new LinearLayout.LayoutParams(0, 48, 1));
        actions.addView(move, new LinearLayout.LayoutParams(0, 48, 1));
        root.addView(actions);
        status = text("برای هر پنل، «گوشی» یا «ترموکس» را بزن. فایل را انتخاب کن؛ کپی/انتقال به پنل دیگر می‌رود.", 13, Color.LTGRAY);
        root.addView(status, new LinearLayout.LayoutParams(-1, -2));
        setContentView(root);
    }

    private Pane makePane(int index) {
        Pane pane = new Pane(index);
        pane.view = new LinearLayout(this);
        pane.view.setOrientation(LinearLayout.VERTICAL);
        pane.view.setPadding(4, 4, 4, 4);
        pane.view.setBackgroundColor(Color.rgb(27, 39, 55));
        LinearLayout bar = new LinearLayout(this);
        Button phone = button("📁 گوشی");
        Button termux = button("ترموکس");
        Button up = button("↑");
        phone.setOnClickListener(v -> { activePane = index; pickTree(index, false); });
        termux.setOnClickListener(v -> { activePane = index; explainTermux(index); });
        up.setOnClickListener(v -> goUp(index));
        bar.addView(phone, new LinearLayout.LayoutParams(0, 48, 1));
        bar.addView(termux, new LinearLayout.LayoutParams(0, 48, 1));
        bar.addView(up, new LinearLayout.LayoutParams(48, 48));
        pane.view.addView(bar);
        pane.path = text((index == 0 ? "پنل بالا" : "پنل پایین") + " · هنوز وصل نشده", 13, Color.rgb(160, 205, 255));
        pane.view.addView(pane.path);
        pane.scroll = new ScrollView(this);
        pane.list = new LinearLayout(this);
        pane.list.setOrientation(LinearLayout.VERTICAL);
        pane.scroll.addView(pane.list);
        pane.view.addView(pane.scroll, new LinearLayout.LayoutParams(-1, 0, 1));
        pane.view.setOnClickListener(v -> activePane = index);
        return pane;
    }

    private void explainTermux(int index) {
        new AlertDialog.Builder(this)
                .setTitle("وصل‌کردن پنل به ترموکس")
                .setMessage("ترموکس پوشهٔ خصوصی خودش را به برنامه‌های دیگر نشان نمی‌دهد. در انتخاب‌گر بعدی، حافظهٔ داخلی گوشی را باز کن و پوشهٔ TwinPane/bridge را انتخاب کن.\n\nاگر پوشه را نساخته‌ای، اول در Termux این‌ها را اجرا کن:\ntermux-setup-storage\nmkdir -p ~/storage/shared/TwinPane/bridge")
                .setNegativeButton("بعداً", null)
                .setPositiveButton("انتخاب پوشهٔ ترموکس", (dialog, which) -> pickTree(index, true))
                .show();
    }

    private void pickTree(int index, boolean isTermux) {
        termuxPickerIndex = isTermux ? index : -1;
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
        startActivityForResult(intent, index == 0 ? PICK_LEFT : PICK_RIGHT);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        int index = request == PICK_LEFT ? 0 : request == PICK_RIGHT ? 1 : -1;
        if (index < 0) return;
        Uri tree = data.getData();
        int flags = data.getFlags() & (Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        getContentResolver().takePersistableUriPermission(tree, flags);
        Pane pane = panes[index];
        pane.tree = tree;
        pane.stack.clear();
        pane.stack.add(DocumentsContract.getTreeDocumentId(tree));
        pane.selected = null;
        pane.location = termuxPickerIndex == index ? "ترموکس · TwinPane/bridge" : "پوشهٔ گوشی";
        termuxPickerIndex = -1;
        getPreferences(0).edit().putString("tree" + index, tree.toString())
                .putString("location" + index, pane.location).apply();
        activePane = index;
        render(index);
        status.setText(pane.location + " وصل شد. حالا پنل دیگر را هم وصل کن.");
    }

    private void render(int index) {
        Pane pane = panes[index];
        pane.list.removeAllViews();
        if (pane.tree == null || pane.stack.isEmpty()) return;
        String folder = pane.stack.peekLast();
        pane.path.setText((index == 0 ? "پنل بالا" : "پنل پایین") + " · " + pane.location + "\n" + folder);
        pane.selected = null;
        try {
            Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(pane.tree, folder);
            List<Entry> entries = new ArrayList<>();
            try (Cursor c = getContentResolver().query(children,
                    new String[]{DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                            DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                            DocumentsContract.Document.COLUMN_MIME_TYPE}, null, null, null)) {
                if (c != null) while (c.moveToNext()) {
                    entries.add(new Entry(c.getString(0), c.getString(1), c.getString(2)));
                }
            }
            Collections.sort(entries, Comparator.comparing((Entry e) -> !e.directory).thenComparing(e -> e.name.toLowerCase()));
            for (Entry entry : entries) {
                TextView row = text((entry.directory ? "▸  " : "    ") + entry.name, 15, Color.WHITE);
                row.setPadding(10, 10, 4, 10);
                row.setBackgroundColor(Color.rgb(34, 49, 68));
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
                lp.setMargins(0, 2, 0, 2);
                pane.list.addView(row, lp);
                row.setOnClickListener(v -> {
                    activePane = index;
                    if (entry.directory) { pane.stack.addLast(entry.id); render(index); }
                    else { pane.selected = entry; row.setBackgroundColor(Color.rgb(39, 91, 130)); }
                });
                row.setOnLongClickListener(v -> {
                    activePane = index;
                    pane.selected = entry;
                    row.setBackgroundColor(Color.rgb(39, 91, 130));
                    return true;
                });
            }
        } catch (Exception error) {
            showError("پوشه خوانده نشد: " + error.getMessage());
        }
    }

    private void goUp(int index) {
        Pane pane = panes[index];
        if (pane.stack.size() > 1) { pane.stack.removeLast(); render(index); }
    }

    private void transfer(boolean move) {
        Pane source = panes[activePane], destination = panes[1 - activePane];
        if (source.tree == null || destination.tree == null) {
            showError("هر دو پنل باید پوشهٔ مجاز داشته باشند."); return;
        }
        if (source.selected == null) { showError("اول یک فایل را لمس کن و انتخابش کن."); return; }
        try {
            copyDocument(source.tree, source.selected.id, destination.tree, destination.stack.peekLast());
            if (move) {
                Uri original = DocumentsContract.buildDocumentUriUsingTree(source.tree, source.selected.id);
                if (!DocumentsContract.deleteDocument(getContentResolver(), original))
                    throw new Exception("کپی شد، ولی حذف فایل اصلی اجازه داده نشد؛ فایل مبدا باقی ماند.");
            }
            source.selected = null;
            render(1 - activePane);
            render(activePane);
            status.setText(move ? "انتقال انجام شد." : "کپی انجام شد.");
        } catch (Exception error) { showError("عملیات انجام نشد: " + error.getMessage()); }
    }

    private void copyDocument(Uri sourceTree, String sourceId, Uri destinationTree, String destinationId) throws Exception {
        Uri source = DocumentsContract.buildDocumentUriUsingTree(sourceTree, sourceId);
        String name, mime;
        try (Cursor c = getContentResolver().query(source, new String[]{
                DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_MIME_TYPE}, null, null, null)) {
            if (c == null || !c.moveToFirst()) throw new Exception("فایل مبدا پیدا نشد.");
            name = c.getString(0); mime = c.getString(1);
        }
        boolean directory = DocumentsContract.Document.MIME_TYPE_DIR.equals(mime);
        Uri created = DocumentsContract.createDocument(getContentResolver(),
                DocumentsContract.buildDocumentUriUsingTree(destinationTree, destinationId), mime, name);
        if (created == null) throw new Exception("پوشهٔ مقصد اجازهٔ ساخت فایل نداد.");
        if (directory) {
            String newId = DocumentsContract.getDocumentId(created);
            Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(sourceTree, sourceId);
            try (Cursor c = getContentResolver().query(children, new String[]{DocumentsContract.Document.COLUMN_DOCUMENT_ID}, null, null, null)) {
                if (c != null) while (c.moveToNext()) copyDocument(sourceTree, c.getString(0), destinationTree, newId);
            }
        } else {
            try (InputStream in = getContentResolver().openInputStream(source);
                 OutputStream out = getContentResolver().openOutputStream(created, "w")) {
                if (in == null || out == null) throw new Exception("خواندن یا نوشتن فایل ممکن نشد.");
                byte[] buffer = new byte[32768];
                int count;
                while ((count = in.read(buffer)) >= 0) out.write(buffer, 0, count);
            }
        }
    }

    private void showError(String message) {
        status.setText(message);
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }

    private TextView text(String value, int size, int color) {
        TextView view = new TextView(this);
        view.setText(value); view.setTextSize(size); view.setTextColor(color);
        return view;
    }

    private Button button(String value) {
        Button button = new Button(this);
        button.setText(value); button.setTextSize(12);
        return button;
    }

    private static final class Entry {
        final String id, name, mime;
        final boolean directory;
        Entry(String id, String name, String mime) {
            this.id = id; this.name = name; this.mime = mime;
            this.directory = DocumentsContract.Document.MIME_TYPE_DIR.equals(mime);
        }
    }

    private static final class Pane {
        final int index;
        Uri tree;
        String location = "";
        final ArrayDeque<String> stack = new ArrayDeque<>();
        Entry selected;
        LinearLayout view, list;
        ScrollView scroll;
        TextView path;
        Pane(int index) { this.index = index; }
    }
}
