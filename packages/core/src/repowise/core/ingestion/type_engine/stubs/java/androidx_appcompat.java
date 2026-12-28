package androidx.appcompat.app;

import androidx.fragment.app.DialogFragment;
import androidx.fragment.app.FragmentActivity;

public class AppCompatActivity extends FragmentActivity implements AppCompatCallback { public ActionBar getSupportActionBar(); }
public class AppCompatDialogFragment extends DialogFragment {}
public class AlertDialog extends AppCompatDialog implements android.content.DialogInterface {}
public class AppCompatDialog extends androidx.activity.ComponentDialog implements AppCompatCallback { public final android.content.Context getContext(); }
