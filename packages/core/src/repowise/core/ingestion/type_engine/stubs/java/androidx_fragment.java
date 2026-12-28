package androidx.fragment.app;

import android.app.Dialog;
import android.content.ComponentCallbacks;
import android.content.Context;
import android.content.DialogInterface;
import android.content.res.Resources;
import android.os.Bundle;
import android.view.LayoutInflater;
import android.view.View;
import androidx.activity.ComponentActivity;
import androidx.lifecycle.LifecycleOwner;
import androidx.lifecycle.ViewModelStoreOwner;

public class FragmentActivity extends ComponentActivity implements RequestPermissionsCallback { public FragmentManager getSupportFragmentManager(); }
public class Fragment implements ComponentCallbacks, View.OnCreateContextMenuListener, LifecycleOwner, ViewModelStoreOwner, SavedStateRegistryOwner { public Context getContext(); public final Context requireContext(); public final FragmentActivity getActivity(); public final FragmentActivity requireActivity(); public final Resources getResources(); public final String getString(int id); public final String getString(int id, Object... args); public final CharSequence getText(int id); public final Bundle getArguments(); public final Bundle requireArguments(); public View getView(); public final View requireView(); public final LayoutInflater getLayoutInflater(); public final Fragment getParentFragment(); public final Fragment requireParentFragment(); public final FragmentManager getParentFragmentManager(); public final FragmentManager getChildFragmentManager(); public LifecycleOwner getViewLifecycleOwner(); public final String getTag(); public final int getId(); }
public class DialogFragment extends Fragment implements DialogInterface.OnCancelListener, DialogInterface.OnDismissListener { public Dialog getDialog(); public final Dialog requireDialog(); }
