package android.view;

import android.content.Context;
import android.content.ContextWrapper;
import android.content.res.Resources;
import android.graphics.drawable.Drawable;

public class ContextThemeWrapper extends ContextWrapper {}
public class View implements Drawable.Callback, KeyEvent.Callback, AccessibilityEventSource { public final Context getContext(); public Resources getResources(); public final <T extends View> T findViewById(int id); public int getId(); public static View inflate(Context context, int id, ViewGroup into); public Object getTag(); public Object getTag(int key); public final ViewParent getParent(); public View getRootView(); public final int getWidth(); public final int getHeight(); public int getVisibility(); public boolean isEnabled(); public interface OnClickListener { void onClick(View view); } public interface OnLongClickListener { boolean onLongClick(View view); } public interface OnCreateContextMenuListener { void onCreateContextMenu(ContextMenu menu, View view, ContextMenu.ContextMenuInfo info); } }
public abstract class ViewGroup extends View implements ViewParent, ViewManager { public View getChildAt(int at); public int getChildCount(); }
public abstract class LayoutInflater { public static LayoutInflater from(Context context); public Context getContext(); public View inflate(int id, ViewGroup into); public View inflate(int id, ViewGroup into, boolean attach); public interface Factory { View onCreateView(String name, Context context, android.util.AttributeSet attributes); } public interface Factory2 extends Factory { View onCreateView(View parent, String name, Context context, android.util.AttributeSet attributes); } }
public interface MenuItem { int getItemId(); CharSequence getTitle(); boolean isChecked(); MenuItem setChecked(boolean on); MenuItem setVisible(boolean on); MenuItem setEnabled(boolean on); MenuItem setTitle(int id); MenuItem setTitle(CharSequence title); MenuItem setIcon(int id); View getActionView(); }
public interface ContextMenu extends Menu { ContextMenu setHeaderTitle(int id); ContextMenu setHeaderTitle(CharSequence title); ContextMenu setHeaderIcon(int id); ContextMenu setHeaderIcon(Drawable icon); ContextMenu setHeaderView(View view); void clearHeader(); interface ContextMenuInfo {} }
public interface Menu { MenuItem findItem(int id); MenuItem getItem(int at); int size(); MenuItem add(CharSequence title); MenuItem add(int id); }
