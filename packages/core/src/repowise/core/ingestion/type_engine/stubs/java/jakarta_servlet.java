package jakarta.servlet;

public interface ServletRequest { String getParameter(String name); String[] getParameterValues(String name); java.util.Map<String, String[]> getParameterMap(); Object getAttribute(String name); String getContentType(); String getCharacterEncoding(); String getProtocol(); String getScheme(); String getServerName(); int getServerPort(); String getRemoteAddr(); String getRemoteHost(); int getContentLength(); java.io.BufferedReader getReader(); java.util.Locale getLocale(); }
public interface ServletResponse { String getContentType(); String getCharacterEncoding(); java.io.PrintWriter getWriter(); boolean isCommitted(); }
public class ServletException extends Exception { public Throwable getRootCause(); }
