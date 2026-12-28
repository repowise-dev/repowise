package io.reactivex.rxjava3.disposables;

public interface Disposable { void dispose(); boolean isDisposed(); }
public final class CompositeDisposable implements Disposable { public CompositeDisposable() {} public boolean add(Disposable d); public void clear(); }
