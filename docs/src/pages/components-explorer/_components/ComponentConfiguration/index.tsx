/* eslint-disable no-nested-ternary */
// Have to disable no-explicit-any, since i have no idea how to type the complex JSON in the config.json files
/* eslint-disable @typescript-eslint/no-explicit-any */
import React from "react";

import Link from "@docusaurus/Link";
import { useHistory } from "@docusaurus/router";
import CodeBlock from "@theme/CodeBlock";
import Tippy from "@tippyjs/react";
import clsx from "clsx";
import { CORE_SCHEMA, dump } from "js-yaml";
import "tippy.js/dist/tippy.css";

import Button from "@site/src/components/Button";

import styles from "./styles.module.css";

const FilterQueryKey = "filter";

// Return list of valid values recursively
function getValidValues(options) {
  let recursiveOptions = [];

  options.forEach((option) => {
    if (option.options) {
      recursiveOptions = recursiveOptions.concat(
        getValidValues(option.options),
      );
    } else if (option.value) {
      recursiveOptions.push(option);
    } else {
      recursiveOptions.push(option);
    }
  });
  return recursiveOptions;
}

// Return div that contains valid values for the config option
function buildValidValues(item: any) {
  if (item.options) {
    const options = item.options.slice();
    const hasFormat = options.some((x) => x.format !== undefined);
    const hasValue = options.some((x) => x.value !== undefined);
    return (
      <>
        {hasFormat && (
          <div className={styles.configVariablesValues}>
            Valid formats:
            <ul className={styles.configVariablesValidValuesValue}>
              {getValidValues(item.options).map(
                (option, index) =>
                  option.format && (
                    <li key={`${option.value}${index}`}>
                      <code>{option.format}</code>
                      {option.description ? `: ${option.description}` : null}
                    </li>
                  ),
              )}
            </ul>
          </div>
        )}
        {hasValue && (
          <div className={styles.configVariablesValues}>
            Valid values:
            <ul className={styles.configVariablesValidValuesValue}>
              {getValidValues(item.options).map((option, index) => (
                <li key={`${option.value}${index}`}>
                  <code>
                    {option.value === undefined
                      ? `<${option.type}>`
                      : option.value}
                  </code>
                  {option.description ? `: ${option.description}` : null}
                </li>
              ))}
            </ul>
          </div>
        )}
      </>
    );
  }
  return null;
}

// Return div with lowest and/or highest value
function buildMinMax(item: any) {
  if (item.valueMin !== undefined || item.valueMax !== undefined) {
    return (
      <div className={styles.configVariablesMinMax}>
        {item.valueMin !== undefined ? (
          <div className={styles.configVariablesMin}>
            Lowest value: <code>{item.valueMin}</code>
          </div>
        ) : null}

        {item.valueMax !== undefined ? (
          <div className={styles.configVariablesMax}>
            Highest value: <code>{item.valueMax}</code>
          </div>
        ) : null}
      </div>
    );
  }
  if (item.lengthMin !== undefined || item.lengthMax !== undefined) {
    return (
      <div className={styles.configVariablesMinMax}>
        {item.lengthMin !== undefined ? (
          <div className={styles.configVariablesMin}>
            Minimum items: <code>{item.lengthMin}</code>
          </div>
        ) : null}

        {item.lengthMax !== undefined ? (
          <div className={styles.configVariablesMax}>
            Maximum items: <code>{item.lengthMax}</code>
          </div>
        ) : null}
      </div>
    );
  }
  return null;
}

// Return div with description
function buildDescription(item: any) {
  let { description } = item;
  if (item.deprecated) {
    description = `<b>DEPRECATED</b>. ${item.name.value}<br><br>${description}`;
  }
  return (
    <div className={styles.configVariablesDescription}>
      {description ? (
        <div
          dangerouslySetInnerHTML={{
            __html: description,
          }}
        />
      ) : (
        "Description missing!"
      )}
    </div>
  );
}

function getName(item: any) {
  if (typeof item.name === "string") {
    return item.name;
  }
  if (item.name.name) {
    return item.name.name;
  }
  return `<${item.name.type}>`;
}

function getDefault(item: any, optional: boolean) {
  function getCodeBlock() {
    return (
      <span className={styles.configVariablesDefault}>
        , default:
        <Tippy
          interactive={true}
          content={
            <span>
              <CodeBlock language="yaml">
                {styles.configVariablesDefault}
                {dump(item.default, {
                  schema: CORE_SCHEMA,
                  lineWidth: -1,
                })}
              </CodeBlock>
            </span>
          }
        >
          <span style={{ borderBottom: "#8792a2 dotted 0.5px" }}>
            {" hover to show)"}
          </span>
        </Tippy>
      </span>
    );
  }

  // Handle object defaults
  if (
    optional &&
    item.default !== null &&
    typeof item.default === "object" &&
    !Array.isArray(item.default) &&
    Object.keys(item.default).length > 0
  ) {
    // Show object defaults in a CodeBlock tooltip
    return getCodeBlock();
  }

  // Handle array defaults
  if (
    optional &&
    item.default !== null &&
    // Only display default values for arrays if the length is greater than zero
    Array.isArray(item.default) &&
    item.default.length > 0
  ) {
    // Show array defaults in a CodeBlock tooltip
    return getCodeBlock();
  }

  // Handle other defaults
  if (
    optional &&
    item.default !== null &&
    !Array.isArray(item.default) &&
    !(typeof item.default === "object")
  ) {
    return (
      <span className={styles.configVariablesDefault}>
        , default: <code>{item.default.toString()}</code>)
      </span>
    );
  }

  if (optional) {
    return ")";
  }
  return null;
}

// Return div with header containing item name/type/required/default value
function buildHeader(item: any) {
  const optional = item.optional || item.inclusive;
  return (
    <div className="config-variables-header">
      {item.name ? (
        <span className={styles.configVariablesName}>{getName(item)}</span>
      ) : null}
      {/* Zero width space to prevent selecting type when double clicking the name */}
      &#8203;
      <span className={styles.configVariablesType}>
        {item.format ? (
          item.format
        ) : item.type === "jinja2_template" ? (
          <Link href="/docs/documentation/configuration/templating">
            Jinja2 template
          </Link>
        ) : (
          item.type
        )}
      </span>
      <span className={styles.configVariablesRequired}>
        {optional ? " (" : null}
        <span
          className={clsx(styles.configVariablesRequired, {
            [styles.true]: !optional,
          })}
        >
          {optional
            ? "optional"
            : item.deprecated
              ? " deprecated"
              : " required"}
        </span>
        {getDefault(item, optional)}
      </span>
    </div>
  );
}

type ComponentConfigurationType = {
  [key: string]: any;
};

function getChildren(item: ComponentConfigurationType) {
  if (item.type === "list" && item.values && Array.isArray(item.values[0])) {
    return item.values[0];
  }
  if (item.type === "map") {
    return item.value;
  }
  return null;
}

function getChildKey(item: ComponentConfigurationType) {
  return item.name ? getName(item) : "";
}

function nameMatches(item: ComponentConfigurationType, query: string) {
  return item.name ? getName(item).toLowerCase().includes(query) : false;
}

// True if the item, or any of its descendants, has a name matching the query
function subtreeMatches(
  item: ComponentConfigurationType,
  query: string,
): boolean {
  if (nameMatches(item, query)) {
    return true;
  }
  const children = getChildren(item);
  return children
    ? children.some((child) => subtreeMatches(child, query))
    : false;
}

// Return div that represents a single config item
function ConfigItem({
  item,
  query,
  ancestorMatched,
}: {
  item: ComponentConfigurationType;
  query: string;
  ancestorMatched: boolean;
}) {
  const [isCollapsed, setIsCollapsed] = React.useState(
    !!(item.type === "map" && item.optional),
  );

  // Listen to the collapse-all event
  React.useEffect(() => {
    const collapseAll = (event) => {
      setIsCollapsed(event.detail.collapse);
    };

    document.addEventListener("collapse-all", collapseAll);

    return () => {
      document.removeEventListener("collapse-all", collapseAll);
    };
  }, []);

  const filtering = query !== "";
  if (filtering && !ancestorMatched && !subtreeMatches(item, query)) {
    return null;
  }

  const children = getChildren(item);
  const selfMatches = filtering && nameMatches(item, query);
  // Open items that contain matches so the matches are visible
  const forceOpen =
    filtering &&
    !ancestorMatched &&
    !!children &&
    children.some((child) => subtreeMatches(child, query));
  const collapsed = isCollapsed && !forceOpen;

  return (
    <div className={styles.configVariablesItem}>
      <div style={{ display: "flex", alignItems: "center" }}>
        {buildHeader(item)}
        {children ? (
          <button
            type="button"
            className={`collapse-button clean-btn menu__caret ${
              collapsed ? "collapsed menu__list-item--collapsed" : ""
            }`}
            onClick={() => setIsCollapsed(!isCollapsed)}
          ></button>
        ) : null}
      </div>
      {buildDescription(item)}
      <div
        className={`collapse-content ${collapsed ? "collapsed" : "expanded"}`}
        aria-expanded={collapsed}
      >
        {buildMinMax(item)}
        {buildValidValues(item)}

        {children ? (
          <div className={styles.configVariablesChildren}>
            {children.map((child, index) => (
              <ConfigItem
                key={`${index}${child.type}${getChildKey(child)}`}
                item={child}
                query={query}
                ancestorMatched={ancestorMatched || selfMatches}
              />
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

function dispatchCollapseAll(collapse: boolean) {
  // Dispatch event to collapse/uncollapse all config items
  const event = new CustomEvent("collapse-all", {
    bubbles: true,
    detail: { collapse },
  });
  document.dispatchEvent(event);
}

// Keep the filter in the URL so that a filtered list can be shared as a link.
function useFilterQuery(): [string, (value: string) => void] {
  const history = useHistory();
  const filter = React.useSyncExternalStore(
    history.listen,
    () =>
      new URLSearchParams(history.location.search).get(FilterQueryKey) ?? "",
    // The query string is not known when the static HTML is generated
    () => "",
  );

  const setFilter = (value: string) => {
    const { location } = history;
    const searchParams = new URLSearchParams(location.search);
    if (value) {
      searchParams.set(FilterQueryKey, value);
    } else {
      searchParams.delete(FilterQueryKey);
    }
    history.replace({ ...location, search: searchParams.toString() });
  };

  return [filter, setFilter];
}

function ComponentConfiguration({
  config,
}: {
  config: ComponentConfigurationType;
}) {
  const [filter, setFilter] = useFilterQuery();
  const query = filter.trim().toLowerCase();
  const hasResults =
    query === "" || config.some((item) => subtreeMatches(item, query));

  return (
    <span>
      <div className={styles.configToolbar}>
        <input
          type="search"
          className={styles.configFilter}
          placeholder="Filter options"
          aria-label="Filter configuration options"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        <Button
          size="sm"
          label="Collapse all"
          variant="secondary"
          onClick={() => dispatchCollapseAll(true)}
        />
        <Button
          size="sm"
          label="Open all"
          variant="secondary"
          onClick={() => dispatchCollapseAll(false)}
        />
      </div>
      <div className={clsx(styles.configVariables)}>
        {config.map((item, index) => (
          <ConfigItem
            key={`${index}${item.type}${getChildKey(item)}`}
            item={item}
            query={query}
            ancestorMatched={false}
          />
        ))}
        {!hasResults && (
          <div className={styles.configNoResults}>
            No options match &quot;{filter.trim()}&quot;.
          </div>
        )}
      </div>
    </span>
  );
}

export default React.memo(ComponentConfiguration);
