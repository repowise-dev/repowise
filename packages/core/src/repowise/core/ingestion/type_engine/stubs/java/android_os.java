package android.os;

import java.io.Serializable;
import java.util.ArrayList;
import java.util.Set;

public interface Parcelable {}
public class BaseBundle { public String getString(String key); public String getString(String key, String or); public int getInt(String key); public int getInt(String key, int or); public long getLong(String key); public long getLong(String key, long or); public boolean getBoolean(String key); public boolean getBoolean(String key, boolean or); public double getDouble(String key); public double getDouble(String key, double or); public String[] getStringArray(String key); public boolean containsKey(String key); public boolean isEmpty(); public Set<String> keySet(); }
public final class Bundle extends BaseBundle implements Cloneable, Parcelable { public Bundle() {} public Bundle(Bundle other) {} public float getFloat(String key); public Bundle getBundle(String key); public CharSequence getCharSequence(String key); public <T extends Parcelable> T getParcelable(String key); public <T extends Parcelable> ArrayList<T> getParcelableArrayList(String key); public Serializable getSerializable(String key); public ArrayList<String> getStringArrayList(String key); }
public class Handler { public Handler() {} public Handler(Looper looper) {} public final Looper getLooper(); public final boolean post(Runnable r); public final boolean postDelayed(Runnable r, long millis); }
public final class Looper { public static Looper getMainLooper(); public static Looper myLooper(); public Thread getThread(); }
