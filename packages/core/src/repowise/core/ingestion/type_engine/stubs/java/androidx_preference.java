package androidx.preference;

import android.content.Context;
import android.content.DialogInterface;
import android.content.SharedPreferences;
import androidx.fragment.app.DialogFragment;
import androidx.fragment.app.Fragment;

public class PreferenceManager { public static SharedPreferences getDefaultSharedPreferences(Context context); public SharedPreferences getSharedPreferences(); public Context getContext(); }
public class Preference implements Comparable<Preference> { public Context getContext(); public String getKey(); public CharSequence getTitle(); public CharSequence getSummary(); public SharedPreferences getSharedPreferences(); public boolean isEnabled(); public boolean isVisible(); }
public abstract class PreferenceFragmentCompat extends Fragment implements PreferenceManager.OnPreferenceTreeClickListener, PreferenceManager.OnDisplayPreferenceDialogListener, PreferenceManager.OnNavigateToScreenListener, DialogPreference.TargetFragment { public PreferenceManager getPreferenceManager(); public <T extends Preference> T findPreference(CharSequence key); }
public abstract class PreferenceDialogFragmentCompat extends DialogFragment implements DialogInterface.OnClickListener {}
