package androidx.documentfile.provider;

import android.content.Context;
import android.net.Uri;

public abstract class DocumentFile { public static DocumentFile fromSingleUri(Context context, Uri uri); public static DocumentFile fromTreeUri(Context context, Uri uri); public abstract String getName(); public abstract String getType(); public abstract Uri getUri(); public abstract boolean isDirectory(); public abstract boolean isFile(); public abstract boolean exists(); public abstract long length(); public abstract DocumentFile[] listFiles(); public DocumentFile getParentFile(); public DocumentFile findFile(String name); public abstract DocumentFile createFile(String type, String name); public abstract DocumentFile createDirectory(String name); }
