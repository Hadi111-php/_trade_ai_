package com.tradeai.futures;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.webkit.MimeTypeMap;

import androidx.activity.result.ActivityResult;
import androidx.documentfile.provider.DocumentFile;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;

import org.json.JSONException;

import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

@CapacitorPlugin(name = "PhoneFiles")
public class PhoneFilesPlugin extends Plugin {
    private static final String PREFS = "phone_file_roots";
    private static final String ROOT_LEFT = "left_uri";
    private static final String ROOT_RIGHT = "right_uri";

    @PluginMethod
    public void getRoots(PluginCall call) {
        JSArray roots = new JSArray();
        roots.put(rootInfo("phone-left", "پنل اول", ROOT_LEFT));
        roots.put(rootInfo("phone-right", "پنل دوم", ROOT_RIGHT));
        JSObject result = new JSObject();
        result.put("ok", true);
        result.put("roots", roots);
        call.resolve(result);
    }

    private JSObject rootInfo(String id, String fallback, String key) {
        String uriValue = prefs().getString(key, null);
        String label = fallback + " — پوشه انتخاب نشده";
        boolean configured = false;
        if (uriValue != null) {
            DocumentFile root = DocumentFile.fromTreeUri(getContext(), Uri.parse(uriValue));
            if (root != null && root.exists() && root.isDirectory()) {
                label = root.getName() == null ? fallback : root.getName();
                configured = true;
            }
        }
        JSObject row = new JSObject();
        row.put("id", id);
        row.put("label", label);
        row.put("available", true);
        row.put("configured", configured);
        return row;
    }

    @PluginMethod
    public void pickRoot(PluginCall call) {
        String pane = call.getString("pane", "");
        if (!"left".equals(pane) && !"right".equals(pane)) {
            call.reject("پنل نامعتبر است");
            return;
        }
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
        startActivityForResult(call, intent, "handleDirectoryPicker");
    }

    @ActivityCallback
    private void handleDirectoryPicker(PluginCall call, ActivityResult result) {
        if (call == null) return;
        if (result.getResultCode() != Activity.RESULT_OK || result.getData() == null
                || result.getData().getData() == null) {
            call.reject("انتخاب پوشه لغو شد");
            return;
        }
        String pane = call.getString("pane", "");
        String key = "left".equals(pane) ? ROOT_LEFT : ROOT_RIGHT;
        Uri treeUri = result.getData().getData();
        int flags = result.getData().getFlags()
                & (Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        try {
            getContext().getContentResolver().takePersistableUriPermission(treeUri, flags);
            String previous = prefs().getString(key, null);
            if (previous != null && !previous.equals(treeUri.toString())) {
                try {
                    getContext().getContentResolver().releasePersistableUriPermission(Uri.parse(previous),
                            Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                } catch (SecurityException ignored) {
                    // The user may already have revoked the former grant in system settings.
                }
            }
            prefs().edit().putString(key, treeUri.toString()).apply();
            DocumentFile root = DocumentFile.fromTreeUri(getContext(), treeUri);
            JSObject response = new JSObject();
            response.put("ok", true);
            response.put("name", root == null || root.getName() == null ? "پوشهٔ انتخاب‌شده" : root.getName());
            response.put("root", "left".equals(pane) ? "phone-left" : "phone-right");
            call.resolve(response);
        } catch (SecurityException exception) {
            call.reject("مجوز پایدار پوشه از Android دریافت نشد", exception);
        }
    }

    @PluginMethod
    public void list(PluginCall call) {
        try {
            String rootId = call.getString("root", "");
            String relativePath = cleanRelative(call.getString("path", ""));
            DocumentFile root = selectedRoot(rootId);
            DocumentFile directory = resolve(root, relativePath);
            if (!directory.isDirectory()) throw new IllegalArgumentException("مسیر انتخابی پوشه نیست");

            JSArray items = new JSArray();
            DocumentFile[] children = directory.listFiles();
            for (DocumentFile child : children) {
                JSObject item = new JSObject();
                String name = child.getName() == null ? "(بدون نام)" : child.getName();
                item.put("name", name);
                item.put("type", child.isDirectory() ? "directory" : child.isFile() ? "file" : "other");
                item.put("size", child.isFile() ? child.length() : JSONObjectNull.VALUE);
                item.put("modified", child.lastModified() > 0 ? child.lastModified() : JSONObjectNull.VALUE);
                items.put(item);
            }
            items = sorted(items);
            JSObject result = new JSObject();
            result.put("ok", true);
            result.put("root", rootId);
            result.put("label", root.getName() == null ? "Android" : root.getName());
            result.put("path", relativePath);
            result.put("parent", parentOf(relativePath));
            result.put("items", items);
            call.resolve(result);
        } catch (Exception exception) {
            call.reject(exception.getMessage() == null ? "خواندن پوشه ناموفق بود" : exception.getMessage(), exception);
        }
    }

    @PluginMethod
    public void transfer(PluginCall call) {
        try {
            String sourceRootId = call.getString("sourceRoot", "");
            String destinationRootId = call.getString("destinationRoot", "");
            String sourcePath = cleanRelative(call.getString("sourcePath", ""));
            String destinationPath = cleanRelative(call.getString("destinationPath", ""));
            String mode = call.getString("mode", "copy");
            if (!"copy".equals(mode) && !"move".equals(mode)) throw new IllegalArgumentException("عملیات باید copy یا move باشد");
            JSArray requested = call.getArray("items");
            if (requested == null || requested.length() == 0 || requested.length() > 100) {
                throw new IllegalArgumentException("یک تا ۱۰۰ مورد را انتخاب کن");
            }

            DocumentFile sourceRoot = selectedRoot(sourceRootId);
            DocumentFile destinationRoot = selectedRoot(destinationRootId);
            DocumentFile sourceDirectory = resolve(sourceRoot, sourcePath);
            DocumentFile destinationDirectory = resolve(destinationRoot, destinationPath);
            if (!sourceDirectory.isDirectory() || !destinationDirectory.isDirectory()) {
                throw new IllegalArgumentException("مبدأ و مقصد باید پوشه باشند");
            }

            List<DocumentFile> sources = new ArrayList<>();
            List<String> names = new ArrayList<>();
            Set<String> uniqueNames = new HashSet<>();
            for (int index = 0; index < requested.length(); index++) {
                String name = requested.getString(index);
                validateName(name);
                if (!uniqueNames.add(name)) throw new IllegalArgumentException("یک مورد دوبار انتخاب شده است");
                DocumentFile source = sourceDirectory.findFile(name);
                if (source == null || !source.exists() || (!source.isFile() && !source.isDirectory())) {
                    throw new IllegalArgumentException("آیتم پیدا نشد یا نوع آن پشتیبانی نمی‌شود: " + name);
                }
                if (destinationDirectory.findFile(name) != null) {
                    throw new IllegalArgumentException("در مقصد از قبل وجود دارد: " + name);
                }
                if (source.isDirectory() && sameTree(sourceRootId, destinationRootId)
                        && isAtOrBelow(destinationPath, joinRelative(sourcePath, name))) {
                    throw new IllegalArgumentException("پوشه داخل خودش کپی/منتقل نمی‌شود");
                }
                sources.add(source);
                names.add(name);
            }

            JSArray completed = new JSArray();
            for (int index = 0; index < sources.size(); index++) {
                DocumentFile source = sources.get(index);
                DocumentFile copy = copyDocument(source, destinationDirectory, names.get(index));
                if ("move".equals(mode) && !source.delete()) {
                    copy.delete();
                    throw new IllegalStateException("کپی انجام شد ولی حذف مبدأ ممکن نشد: " + names.get(index));
                }
                completed.put(names.get(index));
            }
            JSObject result = new JSObject();
            result.put("ok", true);
            result.put("mode", mode);
            result.put("completed", completed);
            call.resolve(result);
        } catch (Exception exception) {
            call.reject(exception.getMessage() == null ? "انتقال فایل انجام نشد" : exception.getMessage(), exception);
        }
    }

    private DocumentFile copyDocument(DocumentFile source, DocumentFile destinationDirectory, String name) throws Exception {
        if (destinationDirectory.findFile(name) != null) throw new IllegalStateException("در مقصد از قبل وجود دارد: " + name);
        if (source.isDirectory()) {
            DocumentFile created = destinationDirectory.createDirectory(name);
            if (created == null) throw new IllegalStateException("ساخت پوشه در مقصد ناموفق بود: " + name);
            try {
                for (DocumentFile child : source.listFiles()) {
                    String childName = child.getName();
                    if (childName == null || (!child.isFile() && !child.isDirectory())) {
                        throw new IllegalStateException("نوع آیتم داخل پوشه پشتیبانی نمی‌شود");
                    }
                    copyDocument(child, created, childName);
                }
                return created;
            } catch (Exception exception) {
                created.delete();
                throw exception;
            }
        }

        String mime = getContext().getContentResolver().getType(source.getUri());
        if (mime == null || mime.isEmpty()) {
            String extension = MimeTypeMap.getFileExtensionFromUrl(name);
            mime = extension == null || extension.isEmpty()
                    ? "application/octet-stream"
                    : MimeTypeMap.getSingleton().getMimeTypeFromExtension(extension.toLowerCase());
            if (mime == null) mime = "application/octet-stream";
        }
        DocumentFile created = destinationDirectory.createFile(mime, name);
        if (created == null) throw new IllegalStateException("ساخت فایل در مقصد ناموفق بود: " + name);
        try (InputStream input = getContext().getContentResolver().openInputStream(source.getUri());
             OutputStream output = getContext().getContentResolver().openOutputStream(created.getUri(), "w")) {
            if (input == null || output == null) throw new IllegalStateException("بازکردن stream فایل ناموفق بود: " + name);
            byte[] buffer = new byte[64 * 1024];
            int count;
            while ((count = input.read(buffer)) != -1) output.write(buffer, 0, count);
            output.flush();
            return created;
        } catch (Exception exception) {
            created.delete();
            throw exception;
        }
    }

    private DocumentFile selectedRoot(String id) {
        String key;
        if ("phone-left".equals(id)) key = ROOT_LEFT;
        else if ("phone-right".equals(id)) key = ROOT_RIGHT;
        else throw new IllegalArgumentException("پنل فایل ناشناخته است");
        String value = prefs().getString(key, null);
        if (value == null) throw new IllegalStateException("ابتدا برای هر پنل پوشه‌ای از Android انتخاب کن");
        DocumentFile root = DocumentFile.fromTreeUri(getContext(), Uri.parse(value));
        if (root == null || !root.exists() || !root.isDirectory()) throw new IllegalStateException("پوشهٔ انتخاب‌شده دیگر در دسترس نیست؛ دوباره انتخابش کن");
        return root;
    }

    private DocumentFile resolve(DocumentFile root, String relative) {
        DocumentFile current = root;
        if (relative.isEmpty()) return current;
        for (String part : relative.split("/")) {
            if (part.isEmpty()) continue;
            if (!current.isDirectory()) throw new IllegalArgumentException("مسیر والد پوشه نیست");
            current = current.findFile(part);
            if (current == null || !current.exists()) throw new IllegalArgumentException("مسیر پیدا نشد: " + relative);
        }
        return current;
    }

    private String cleanRelative(String input) {
        String value = input == null ? "" : input;
        if (value.startsWith("/") || value.contains("\\") || value.indexOf('\0') >= 0) {
            throw new IllegalArgumentException("مسیر نامعتبر است");
        }
        for (String segment : value.split("/")) {
            if ("..".equals(segment) || ".".equals(segment)) throw new IllegalArgumentException("مسیر بیرون از پوشهٔ انتخاب‌شده مجاز نیست");
        }
        return value;
    }

    private void validateName(String name) {
        if (name == null || name.isEmpty() || ".".equals(name) || "..".equals(name)
                || name.contains("/") || name.contains("\\") || name.indexOf('\0') >= 0) {
            throw new IllegalArgumentException("نام فایل نامعتبر است");
        }
    }

    private boolean sameTree(String sourceId, String destinationId) {
        String from = prefs().getString("phone-left".equals(sourceId) ? ROOT_LEFT : ROOT_RIGHT, null);
        String to = prefs().getString("phone-left".equals(destinationId) ? ROOT_LEFT : ROOT_RIGHT, null);
        return from != null && from.equals(to);
    }

    private boolean isAtOrBelow(String candidate, String parent) {
        return candidate.equals(parent) || candidate.startsWith(parent + "/");
    }

    private String joinRelative(String parent, String child) {
        return parent == null || parent.isEmpty() ? child : parent + "/" + child;
    }

    private String parentOf(String path) {
        if (path == null || path.isEmpty()) return null;
        int index = path.lastIndexOf('/');
        return index < 0 ? "" : path.substring(0, index);
    }

    private SharedPreferences prefs() {
        return getContext().getSharedPreferences(PREFS, Activity.MODE_PRIVATE);
    }

    private JSArray sorted(JSArray input) throws JSONException {
        List<JSObject> rows = new ArrayList<>();
        for (int i = 0; i < input.length(); i++) rows.add(JSObject.fromJSONObject(input.getJSONObject(i)));
        rows.sort((a, b) -> {
            boolean aDir = "directory".equals(a.optString("type"));
            boolean bDir = "directory".equals(b.optString("type"));
            if (aDir != bDir) return aDir ? -1 : 1;
            return a.optString("name").compareToIgnoreCase(b.optString("name"));
        });
        JSArray output = new JSArray();
        for (JSObject row : rows) output.put(row);
        return output;
    }

    private static final class JSONObjectNull {
        static final Object VALUE = org.json.JSONObject.NULL;
    }
}
