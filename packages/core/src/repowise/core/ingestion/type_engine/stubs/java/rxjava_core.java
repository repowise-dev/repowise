package io.reactivex.rxjava3.core;

import io.reactivex.rxjava3.disposables.Disposable;
import io.reactivex.rxjava3.functions.Action;
import io.reactivex.rxjava3.functions.BiConsumer;
import io.reactivex.rxjava3.functions.Consumer;
import io.reactivex.rxjava3.functions.Function;
import io.reactivex.rxjava3.functions.Predicate;
import io.reactivex.rxjava3.functions.Supplier;
import java.util.List;
import java.util.concurrent.Callable;

public abstract class Scheduler {}
public enum BackpressureStrategy { MISSING, ERROR, BUFFER, DROP, LATEST }
public interface Observer<T> { void onSubscribe(Disposable d); void onNext(T v); void onError(Throwable e); void onComplete(); }
public interface MaybeObserver<T> { void onSubscribe(Disposable d); void onSuccess(T v); void onError(Throwable e); void onComplete(); }
public interface SingleObserver<T> { void onSubscribe(Disposable d); void onSuccess(T v); void onError(Throwable e); }
public interface CompletableObserver { void onSubscribe(Disposable d); void onComplete(); void onError(Throwable e); }
public interface ObservableSource<T> { void subscribe(Observer<? super T> to); }
public interface MaybeSource<T> { void subscribe(MaybeObserver<? super T> to); }
public interface SingleSource<T> { void subscribe(SingleObserver<? super T> to); }
public interface CompletableSource { void subscribe(CompletableObserver to); }
public interface Emitter<T> { void onNext(T v); void onError(Throwable e); void onComplete(); }
public interface ObservableEmitter<T> extends Emitter<T> { boolean isDisposed(); }
public interface FlowableEmitter<T> extends Emitter<T> { boolean isCancelled(); }
public interface MaybeEmitter<T> { void onSuccess(T v); void onError(Throwable e); void onComplete(); boolean isDisposed(); }
public interface SingleEmitter<T> { void onSuccess(T v); void onError(Throwable e); boolean isDisposed(); }
public interface CompletableEmitter { void onComplete(); void onError(Throwable e); boolean isDisposed(); }
public interface ObservableOnSubscribe<T> { void subscribe(ObservableEmitter<T> to); }
public interface FlowableOnSubscribe<T> { void subscribe(FlowableEmitter<T> to); }
public interface MaybeOnSubscribe<T> { void subscribe(MaybeEmitter<T> to); }
public interface SingleOnSubscribe<T> { void subscribe(SingleEmitter<T> to); }
public interface CompletableOnSubscribe { void subscribe(CompletableEmitter to); }

public abstract class Observable<T> implements ObservableSource<T> {
  public static <T> Observable<T> create(ObservableOnSubscribe<T> make);
  public static <T> Observable<T> just(T v);
  public static <T> Observable<T> error(Throwable e);
  public static <T> Observable<T> defer(Supplier<? extends ObservableSource<? extends T>> make);
  public static <T> Observable<T> fromCallable(Callable<? extends T> make);
  public static <T> Observable<T> empty();
  public static <T> Observable<T> fromIterable(Iterable<? extends T> all);
  public static <T> Observable<T> fromArray(T... all);
  public final Observable<T> subscribeOn(Scheduler s);
  public final Observable<T> observeOn(Scheduler s);
  public final <R> Observable<R> map(Function<? super T, ? extends R> by);
  public final <R> Observable<R> flatMap(Function<? super T, ? extends ObservableSource<? extends R>> by);
  public final Observable<T> filter(Predicate<? super T> p);
  public final Observable<T> doOnNext(Consumer<? super T> each);
  public final Observable<T> doOnError(Consumer<? super Throwable> each);
  public final Observable<T> doOnSubscribe(Consumer<? super Disposable> each);
  public final Observable<T> doFinally(Action then);
  public final Observable<T> onErrorReturn(Function<? super Throwable, ? extends T> by);
  public final Observable<T> onErrorReturnItem(T v);
  public final Disposable subscribe();
  public final Disposable subscribe(Consumer<? super T> each);
  public final Disposable subscribe(Consumer<? super T> each, Consumer<? super Throwable> error);
  public final Disposable subscribe(Consumer<? super T> each, Consumer<? super Throwable> error, Action done);
  public final T blockingFirst();
  public final T blockingLast();
  public final T blockingSingle();
  public final Single<List<T>> toList();
  public final Maybe<T> firstElement();
  public final Single<T> firstOrError();
}
public abstract class Flowable<T> implements org.reactivestreams.Publisher<T> {
  public static <T> Flowable<T> create(FlowableOnSubscribe<T> make, BackpressureStrategy how);
  public static <T> Flowable<T> just(T v);
  public static <T> Flowable<T> error(Throwable e);
  public static <T> Flowable<T> defer(Supplier<? extends org.reactivestreams.Publisher<? extends T>> make);
  public static <T> Flowable<T> fromCallable(Callable<? extends T> make);
  public static <T> Flowable<T> empty();
  public static <T> Flowable<T> fromIterable(Iterable<? extends T> all);
  public static <T> Flowable<T> fromArray(T... all);
  public final Flowable<T> subscribeOn(Scheduler s);
  public final Flowable<T> observeOn(Scheduler s);
  public final <R> Flowable<R> map(Function<? super T, ? extends R> by);
  public final <R> Flowable<R> flatMap(Function<? super T, ? extends org.reactivestreams.Publisher<? extends R>> by);
  public final Flowable<T> filter(Predicate<? super T> p);
  public final Flowable<T> doOnNext(Consumer<? super T> each);
  public final Flowable<T> doOnError(Consumer<? super Throwable> each);
  public final Flowable<T> doFinally(Action then);
  public final Flowable<T> onErrorReturn(Function<? super Throwable, ? extends T> by);
  public final Flowable<T> onErrorReturnItem(T v);
  public final Disposable subscribe();
  public final Disposable subscribe(Consumer<? super T> each);
  public final Disposable subscribe(Consumer<? super T> each, Consumer<? super Throwable> error);
  public final Disposable subscribe(Consumer<? super T> each, Consumer<? super Throwable> error, Action done);
  public final T blockingFirst();
  public final T blockingLast();
  public final T blockingSingle();
  public final Single<List<T>> toList();
  public final Maybe<T> firstElement();
  public final Single<T> firstOrError();
}
public abstract class Maybe<T> implements MaybeSource<T> {
  public static <T> Maybe<T> create(MaybeOnSubscribe<T> make);
  public static <T> Maybe<T> just(T v);
  public static <T> Maybe<T> error(Throwable e);
  public static <T> Maybe<T> defer(Supplier<? extends MaybeSource<? extends T>> make);
  public static <T> Maybe<T> fromCallable(Callable<? extends T> make);
  public static <T> Maybe<T> empty();
  public final Maybe<T> subscribeOn(Scheduler s);
  public final Maybe<T> observeOn(Scheduler s);
  public final <R> Maybe<R> map(Function<? super T, ? extends R> by);
  public final <R> Maybe<R> flatMap(Function<? super T, ? extends MaybeSource<? extends R>> by);
  public final Maybe<T> filter(Predicate<? super T> p);
  public final Maybe<T> doOnSuccess(Consumer<? super T> each);
  public final Maybe<T> doOnError(Consumer<? super Throwable> each);
  public final Maybe<T> doOnSubscribe(Consumer<? super Disposable> each);
  public final Maybe<T> doFinally(Action then);
  public final Maybe<T> onErrorReturn(Function<? super Throwable, ? extends T> by);
  public final Maybe<T> onErrorReturnItem(T v);
  public final Disposable subscribe();
  public final Disposable subscribe(Consumer<? super T> each);
  public final Disposable subscribe(Consumer<? super T> each, Consumer<? super Throwable> error);
  public final Disposable subscribe(Consumer<? super T> each, Consumer<? super Throwable> error, Action done);
  public final T blockingGet();
}
public abstract class Single<T> implements SingleSource<T> {
  public static <T> Single<T> create(SingleOnSubscribe<T> make);
  public static <T> Single<T> just(T v);
  public static <T> Single<T> error(Throwable e);
  public static <T> Single<T> defer(Supplier<? extends SingleSource<? extends T>> make);
  public static <T> Single<T> fromCallable(Callable<? extends T> make);
  public final Single<T> subscribeOn(Scheduler s);
  public final Single<T> observeOn(Scheduler s);
  public final <R> Single<R> map(Function<? super T, ? extends R> by);
  public final <R> Single<R> flatMap(Function<? super T, ? extends SingleSource<? extends R>> by);
  public final Maybe<T> filter(Predicate<? super T> p);
  public final Single<T> doOnSuccess(Consumer<? super T> each);
  public final Single<T> doOnError(Consumer<? super Throwable> each);
  public final Single<T> doOnSubscribe(Consumer<? super Disposable> each);
  public final Single<T> doFinally(Action then);
  public final Single<T> onErrorReturn(Function<? super Throwable, ? extends T> by);
  public final Single<T> onErrorReturnItem(T v);
  public final Disposable subscribe();
  public final Disposable subscribe(Consumer<? super T> each);
  public final Disposable subscribe(Consumer<? super T> each, Consumer<? super Throwable> error);
  public final Disposable subscribe(BiConsumer<? super T, ? super Throwable> each);
  public final T blockingGet();
}
public abstract class Completable implements CompletableSource {
  public static Completable create(CompletableOnSubscribe make);
  public static Completable complete();
  public static Completable fromAction(Action a);
  public static Completable fromRunnable(Runnable r);
  public static Completable fromCallable(Callable<?> c);
  public final Completable subscribeOn(Scheduler s);
  public final Completable observeOn(Scheduler s);
  public final Completable doOnComplete(Action then);
  public final Completable doOnError(Consumer<? super Throwable> each);
  public final Completable doFinally(Action then);
  public final Completable andThen(CompletableSource next);
  public final <T> Observable<T> andThen(ObservableSource<T> next);
  public final <T> Flowable<T> andThen(org.reactivestreams.Publisher<T> next);
  public final <T> Single<T> andThen(SingleSource<T> next);
  public final <T> Maybe<T> andThen(MaybeSource<T> next);
  public final Disposable subscribe();
  public final Disposable subscribe(Action done);
  public final Disposable subscribe(Action done, Consumer<? super Throwable> error);
  public final void blockingAwait();
}
