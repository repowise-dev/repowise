package android.content;

import android.content.res.AssetManager;
import android.content.res.Resources;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Looper;
import android.os.Parcelable;
import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.Serializable;
import java.util.Map;
import java.util.Set;

public abstract class Context { public final String getString(int id); public final String getString(int id, Object... args); public final CharSequence getText(int id); public final int getColor(int id); public Resources getResources(); public AssetManager getAssets(); public Context getApplicationContext(); public Context createConfigurationContext(android.content.res.Configuration c); public ContentResolver getContentResolver(); public PackageManager getPackageManager(); public String getPackageName(); public Looper getMainLooper(); public File getFilesDir(); public File getCacheDir(); public File getExternalFilesDir(String type); public File getExternalCacheDir(); public SharedPreferences getSharedPreferences(String name, int mode); public Object getSystemService(String name); public <T> T getSystemService(Class<T> type); }
public class ContextWrapper extends Context { public ContextWrapper(Context base) {} public Context getBaseContext(); }
public abstract class ContentProvider { public final Context getContext(); }
public abstract class ContentResolver { public final String getType(Uri uri); public final Cursor query(Uri uri, String[] columns, String where, String[] args, String order); public final InputStream openInputStream(Uri uri); public final OutputStream openOutputStream(Uri uri); public final OutputStream openOutputStream(Uri uri, String mode); public final Uri insert(Uri uri, ContentValues values); public final int delete(Uri uri, String where, String[] args); public final int update(Uri uri, ContentValues values, String where, String[] args); }
public final class ContentValues implements Parcelable { public Object get(String key); public String getAsString(String key); public Long getAsLong(String key); public Integer getAsInteger(String key); public Float getAsFloat(String key); public Double getAsDouble(String key); public Boolean getAsBoolean(String key); public byte[] getAsByteArray(String key); public boolean containsKey(String key); public int size(); }
public class Intent implements Parcelable, Cloneable { public Intent() {} public Intent(Intent other) {} public Intent(String action) {} public Intent(String action, Uri uri) {} public Intent(Context from, Class<?> to) {} public String getAction(); public Uri getData(); public Bundle getExtras(); public String getType(); public boolean hasExtra(String key); public String getStringExtra(String key); public int getIntExtra(String key, int or); public long getLongExtra(String key, long or); public boolean getBooleanExtra(String key, boolean or); public Bundle getBundleExtra(String key); public <T extends Parcelable> T getParcelableExtra(String key); public Serializable getSerializableExtra(String key); public String[] getStringArrayExtra(String key); public Intent setAction(String action); public Intent setData(Uri uri); public Intent setType(String type); public Intent setFlags(int flags); public Intent addFlags(int flags); public Intent setPackage(String name); public Intent putExtras(Bundle extras); }
public interface SharedPreferences { public String getString(String key, String or); public int getInt(String key, int or); public long getLong(String key, long or); public float getFloat(String key, float or); public boolean getBoolean(String key, boolean or); public Set<String> getStringSet(String key, Set<String> or); public Map<String, ?> getAll(); public boolean contains(String key); public Editor edit(); public interface Editor { public Editor putString(String key, String value); public Editor putInt(String key, int value); public Editor putLong(String key, long value); public Editor putFloat(String key, float value); public Editor putBoolean(String key, boolean value); public Editor putStringSet(String key, Set<String> value); public Editor remove(String key); public Editor clear(); public boolean commit(); public void apply(); } public interface OnSharedPreferenceChangeListener { void onSharedPreferenceChanged(SharedPreferences held, String key); } }
public interface DialogInterface { public interface OnClickListener { void onClick(DialogInterface dialog, int which); } public interface OnDismissListener { void onDismiss(DialogInterface dialog); } public interface OnCancelListener { void onCancel(DialogInterface dialog); } }
public abstract class BroadcastReceiver {}
