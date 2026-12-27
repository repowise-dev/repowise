package androidx.recyclerview.widget;

import android.view.View;
import android.view.ViewGroup;

public class RecyclerView extends ViewGroup implements ScrollingView, NestedScrollingChild2, NestedScrollingChild3 { public Adapter getAdapter(); public abstract static class ViewHolder { public final View itemView; public ViewHolder(View view) {} public final int getAdapterPosition(); public final int getBindingAdapterPosition(); public final int getAbsoluteAdapterPosition(); public final int getLayoutPosition(); } public abstract static class Adapter<VH extends ViewHolder> {} }
