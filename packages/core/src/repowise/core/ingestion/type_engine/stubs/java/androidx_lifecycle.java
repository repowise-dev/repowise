package androidx.lifecycle;

import android.app.Application;

public interface LifecycleOwner { androidx.lifecycle.Lifecycle getLifecycle(); }
public interface ViewModelStoreOwner { androidx.lifecycle.ViewModelStore getViewModelStore(); }
public abstract class ViewModel {}
public class AndroidViewModel extends ViewModel { public AndroidViewModel(Application app) {} public <T extends Application> T getApplication(); }
public class LifecycleService extends android.app.Service implements LifecycleOwner {}
public abstract class LiveData<T> { public T getValue(); public void observe(LifecycleOwner owner, Observer<? super T> observer); public void observeForever(Observer<? super T> observer); }
public class MutableLiveData<T> extends LiveData<T> { public MutableLiveData() {} public MutableLiveData(T value) {} public void setValue(T value); public void postValue(T value); }
public interface Observer<T> { void onChanged(T value); }
