package android.app;

import android.content.ComponentCallbacks2;
import android.content.Context;
import android.content.ContextWrapper;
import android.content.DialogInterface;
import android.content.Intent;
import android.view.ContextThemeWrapper;
import android.view.KeyEvent;
import android.view.LayoutInflater;
import android.view.View;
import android.view.Window;

public class Activity extends ContextThemeWrapper implements LayoutInflater.Factory2, Window.Callback, KeyEvent.Callback, View.OnCreateContextMenuListener, ComponentCallbacks2 { public Intent getIntent(); public Window getWindow(); public LayoutInflater getLayoutInflater(); public final Application getApplication(); public <T extends View> T findViewById(int id); public final CharSequence getTitle(); public View getCurrentFocus(); public int getTaskId(); }
public class Application extends ContextWrapper implements ComponentCallbacks2 {}
public abstract class Service extends ContextWrapper implements ComponentCallbacks2 { public final Application getApplication(); }
public abstract class IntentService extends Service {}
public class Dialog implements DialogInterface, Window.Callback, KeyEvent.Callback, View.OnCreateContextMenuListener { public final Context getContext(); public Window getWindow(); public LayoutInflater getLayoutInflater(); public <T extends View> T findViewById(int id); }
public class AlertDialog extends Dialog {}
