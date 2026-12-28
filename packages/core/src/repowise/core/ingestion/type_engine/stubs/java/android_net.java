package android.net;

import android.os.Parcelable;
import java.io.File;
import java.util.List;

public abstract class Uri implements Parcelable, Comparable<Uri> { public static Uri parse(String s); public static Uri fromFile(File f); public static String encode(String s); public static String decode(String s); public static Uri withAppendedPath(Uri base, String path); public abstract String getScheme(); public abstract String getHost(); public abstract String getPath(); public abstract String getQuery(); public abstract String getFragment(); public abstract String getAuthority(); public abstract String getLastPathSegment(); public abstract List<String> getPathSegments(); public String getQueryParameter(String key); public abstract Builder buildUpon(); public static final class Builder { public Builder() {} public Builder scheme(String s); public Builder authority(String s); public Builder path(String s); public Builder appendPath(String s); public Builder appendQueryParameter(String key, String value); public Uri build(); } }
