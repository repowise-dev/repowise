package android.content.res;

import android.graphics.drawable.Drawable;
import java.io.InputStream;
import java.util.Locale;

public class Resources { public String getString(int id); public String getString(int id, Object... args); public CharSequence getText(int id); public String getQuantityString(int id, int n); public String getQuantityString(int id, int n, Object... args); public String[] getStringArray(int id); public int[] getIntArray(int id); public int getInteger(int id); public boolean getBoolean(int id); public int getColor(int id); public float getDimension(int id); public int getDimensionPixelSize(int id); public Drawable getDrawable(int id); public Configuration getConfiguration(); public InputStream openRawResource(int id); public final AssetManager getAssets(); }
public final class AssetManager implements AutoCloseable { public InputStream open(String name); public String[] list(String path); }
